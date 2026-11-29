"""Shared-plane query model with depth/context fusion and an anisotropic 3D candidate."""

from __future__ import annotations

import torch
from torch import nn
from torch.nn import functional as F

from .model import ResidualBlock, _heads


class VolumeQueryNet(nn.Module):
    """One query owns a mask across the entire slab, not a new ID in each plane."""

    def __init__(self, width=24, queries=32, mode="2.5d", channels=6):
        super().__init__()
        if mode not in {"2d", "2.5d", "3d"}:
            raise ValueError("mode must be 2d, 2.5d or 3d")
        self.mode, self.queries = mode, queries
        self.encoder = nn.Sequential(
            ResidualBlock(channels, width),
            nn.AvgPool2d(2),
            ResidualBlock(width, width * 2),
            nn.AvgPool2d(2),
            ResidualBlock(width * 2, width),
        )
        self.detail = nn.Conv2d(channels, width, 3, padding=1)
        self.depth = nn.Sequential(
            nn.Linear(1, width), nn.SiLU(), nn.Linear(width, width)
        )
        self.volume = (
            nn.Sequential(
                nn.Conv3d(width, width, (1, 3, 3), padding=(0, 1, 1)),
                nn.SiLU(),
                nn.Conv3d(width, width, (3, 1, 1), padding=(1, 0, 0)),
            )
            if mode == "3d"
            else nn.Identity()
        )
        self.query = nn.Embedding(queries, width)
        self.attention = nn.MultiheadAttention(width, _heads(width), batch_first=True)
        self.refine = ResidualBlock(width * 2, width)
        self.semantic = nn.Conv2d(width, 2, 1)
        self.association = nn.Conv2d(width, width, 1)
        self.mask_query = nn.Linear(width, width)
        self.objectness = nn.Linear(width, 1)

    def forward(self, image, context, z_relative, plane_valid, **_):
        b, z, c, h, w = image.shape
        if not plane_valid.any(1).all():
            raise ValueError("Every slab requires at least one valid focal plane")
        if self.mode == "2d" and z != 1:
            raise ValueError("2d candidate uses window=1")
        encoded = self.encoder(image.reshape(b * z, c, h, w))
        _, d, eh, ew = encoded.shape
        encoded = encoded.reshape(b, z, d, eh, ew)
        position = self.depth(z_relative[..., None])[:, :, :, None, None]
        encoded = (encoded + position) * plane_valid[:, :, None, None, None]
        if self.mode == "3d":
            encoded = encoded + self.volume(encoded.transpose(1, 2)).transpose(1, 2)
        encoded = encoded * plane_valid[:, :, None, None, None]
        tokens = (
            F.adaptive_avg_pool2d(encoded.reshape(b * z, d, eh, ew), 4)
            .reshape(b, z, d, 16)
            .permute(0, 1, 3, 2)
            .reshape(b, z * 16, d)
        )
        global_context = self.encoder(context)
        tokens = torch.cat(
            (
                tokens,
                F.adaptive_avg_pool2d(global_context, 4).flatten(2).transpose(1, 2),
            ),
            1,
        )
        invalid = torch.cat(
            (
                ~plane_valid.repeat_interleave(16, 1),
                torch.zeros((b, 16), device=image.device, dtype=torch.bool),
            ),
            1,
        )
        query = self.query.weight[None].expand(b, -1, -1)
        attended, _ = self.attention(
            query, tokens, tokens, key_padding_mask=invalid, need_weights=False
        )
        query = query + attended
        fused = F.interpolate(
            encoded.reshape(b * z, d, eh, ew),
            (h, w),
            mode="bilinear",
            align_corners=False,
        )
        pixels = self.refine(
            torch.cat((fused, self.detail(image.reshape(b * z, c, h, w))), 1)
        )
        masks = torch.einsum(
            "bqd,bzdhw->bqzhw", self.mask_query(query), pixels.reshape(b, z, d, h, w)
        )
        embeddings = F.normalize(self.association(pixels), dim=1).reshape(b, z, d, h, w)
        return {
            "mask_logits": masks,
            "objectness_logits": self.objectness(query).squeeze(-1),
            "semantic_logits": self.semantic(pixels).reshape(b, z, 2, h, w),
            "embeddings": embeddings,
        }
