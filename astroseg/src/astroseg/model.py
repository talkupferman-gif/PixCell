"""Attention U-Net with query-conditioned, overlap-capable instance masks."""

from __future__ import annotations

import torch
from torch import nn
from torch.nn import functional as F


def _groups(channels: int) -> int:
    return next(group for group in (8, 4, 2, 1) if channels % group == 0)


def _heads(channels: int) -> int:
    return next(heads for heads in (8, 4, 2, 1) if channels % heads == 0)


class ResidualBlock(nn.Module):
    def __init__(self, source: int, target: int) -> None:
        super().__init__()
        self.body = nn.Sequential(
            nn.Conv2d(source, target, 3, padding=1, bias=False),
            nn.GroupNorm(_groups(target), target),
            nn.SiLU(),
            nn.Conv2d(target, target, 3, padding=1, bias=False),
            nn.GroupNorm(_groups(target), target),
        )
        self.skip = nn.Identity() if source == target else nn.Conv2d(source, target, 1, bias=False)

    def forward(self, value: torch.Tensor) -> torch.Tensor:
        return F.silu(self.body(value) + self.skip(value))


class DoubleResidual(nn.Module):
    """Two residual blocks for slightly deeper encoders/decoders."""

    def __init__(self, source: int, target: int) -> None:
        super().__init__()
        self.blocks = nn.Sequential(ResidualBlock(source, target), ResidualBlock(target, target))

    def forward(self, value: torch.Tensor) -> torch.Tensor:
        return self.blocks(value)


class AttentionGate(nn.Module):
    def __init__(self, skip_channels: int, gate_channels: int) -> None:
        super().__init__()
        hidden = max(8, min(skip_channels, gate_channels) // 2)
        self.skip = nn.Conv2d(skip_channels, hidden, 1)
        self.gate = nn.Conv2d(gate_channels, hidden, 1)
        self.score = nn.Conv2d(hidden, 1, 1)

    def forward(self, skip: torch.Tensor, gate: torch.Tensor) -> torch.Tensor:
        gate = F.interpolate(gate, size=skip.shape[-2:], mode="bilinear", align_corners=False)
        return skip * torch.sigmoid(self.score(F.silu(self.skip(skip) + self.gate(gate))))


class UpBlock(nn.Module):
    def __init__(self, source: int, skip: int, target: int, deep: bool = True) -> None:
        super().__init__()
        self.gate = AttentionGate(skip, source)
        block_cls = DoubleResidual if deep else ResidualBlock
        self.block = block_cls(source + skip, target)

    def forward(self, value: torch.Tensor, skip: torch.Tensor) -> torch.Tensor:
        value = F.interpolate(value, size=skip.shape[-2:], mode="bilinear", align_corners=False)
        return self.block(torch.cat((value, self.gate(skip, value)), 1))


class QueryAstroSeg(nn.Module):
    """Mask2Former-like queries over a deeper Attention U-Net.

    Each query predicts a full-resolution mask, interior distance field, and
    Omnipose-style distance gradients (∂d/∂y, ∂d/∂x), so crossings do not force
    a single owner raster.
    """

    def __init__(self, input_channels: int, width: int = 48, queries: int = 48, deep: bool = True) -> None:
        super().__init__()
        self.queries = queries
        self.width = width
        self.deep = deep
        enc = DoubleResidual if deep else ResidualBlock
        self.e1 = enc(input_channels, width)
        self.e2 = enc(width, width * 2)
        self.e3 = enc(width * 2, width * 4)
        self.e4 = enc(width * 4, width * 8)
        self.pool = nn.MaxPool2d(2)
        self.bottleneck = enc(width * 8, width * 16)
        self.u3 = UpBlock(width * 16, width * 8, width * 8, deep=deep)
        self.u2 = UpBlock(width * 8, width * 4, width * 4, deep=deep)
        self.u1 = UpBlock(width * 4, width * 2, width * 2, deep=deep)
        self.u0 = UpBlock(width * 2, width, width, deep=deep)
        self.semantic = nn.Conv2d(width, 2, 1)
        self.embedding = nn.Conv2d(width, width, 1)
        self.token_projection = nn.Conv2d(width * 16, width, 1)
        self.query = nn.Embedding(queries, width)
        self.context = nn.MultiheadAttention(width, num_heads=_heads(width), batch_first=True)
        self.objectness = nn.Linear(width, 1)
        self.mask_projection = nn.Linear(width, width)
        self.distance_projection = nn.Linear(width, width)
        self.gradient_projection = nn.Linear(width, width * 2)

    def forward(self, image: torch.Tensor) -> dict[str, torch.Tensor]:
        e1 = self.e1(image)
        e2 = self.e2(self.pool(e1))
        e3 = self.e3(self.pool(e2))
        e4 = self.e4(self.pool(e3))
        bottleneck = self.bottleneck(self.pool(e4))
        decoded = self.u0(self.u1(self.u2(self.u3(bottleneck, e4), e3), e2), e1)
        pixels = self.embedding(decoded)
        tokens = F.adaptive_avg_pool2d(self.token_projection(bottleneck), (16, 16)).flatten(2).transpose(1, 2)
        query = self.query.weight.unsqueeze(0).expand(image.shape[0], -1, -1)
        query, _ = self.context(query, tokens, tokens, need_weights=False)
        masks = torch.einsum("bqc,bchw->bqhw", self.mask_projection(query), pixels)
        distance = torch.sigmoid(torch.einsum("bqc,bchw->bqhw", self.distance_projection(query), pixels))
        grad_tokens = self.gradient_projection(query).reshape(image.shape[0], self.queries, 2, self.width)
        gradients = torch.einsum("bqdc,bchw->bqdhw", grad_tokens, pixels)
        return {
            "semantic_logits": self.semantic(decoded),
            "objectness_logits": self.objectness(query).squeeze(-1),
            "mask_logits": masks,
            "distance": distance,
            "gradients": gradients,
        }
