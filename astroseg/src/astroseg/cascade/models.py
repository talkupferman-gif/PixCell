"""Trainable center/extent detector and prompted, anisotropic focal-volume U-Net.

These are new architectures with no bundled pretrained biological weights.
The detector's centers are target points, not necessarily geometric box centers.
"""

from __future__ import annotations

import torch
from torch import nn
from torch.nn import functional as F


class Block(nn.Module):
    def __init__(self, cin, cout):
        super().__init__()
        groups = next(g for g in (8, 4, 2, 1) if cout % g == 0)
        self.layers = nn.Sequential(
            nn.Conv2d(cin, cout, 3, padding=1),
            nn.GroupNorm(groups, cout),
            nn.SiLU(),
            nn.Conv2d(cout, cout, 3, padding=1),
            nn.GroupNorm(groups, cout),
        )
        self.skip = nn.Conv2d(cin, cout, 1) if cin != cout else nn.Identity()

    def forward(self, x):
        return F.silu(self.layers(x) + self.skip(x))


class CellDetector(nn.Module):
    """One foreground class; stride-4 target heatmap and full-cell box extents."""

    stride = 4

    def __init__(self, width=32):
        super().__init__()
        self.e0, self.e1, self.e2, self.e3 = (
            Block(3, width),
            Block(width, width * 2),
            Block(width * 2, width * 4),
            Block(width * 4, width * 8),
        )
        self.fuse = Block(width * 12, width * 4)
        self.center, self.offset, self.extent = (
            nn.Conv2d(width * 4, 1, 1),
            nn.Conv2d(width * 4, 2, 1),
            nn.Conv2d(width * 4, 4, 1),
        )
        nn.init.constant_(self.center.bias, -4.0)

    def forward(self, image):
        x = self.e0(image)
        x = self.e1(F.avg_pool2d(x, 2))
        fine = self.e2(F.avg_pool2d(x, 2))
        context = self.e3(F.avg_pool2d(fine, 2))
        x = self.fuse(
            torch.cat(
                [
                    fine,
                    F.interpolate(
                        context, fine.shape[-2:], mode="bilinear", align_corners=False
                    ),
                ],
                1,
            )
        )
        return dict(
            center_logits=self.center(x),
            offsets=self.offset(x).sigmoid(),
            extents=F.softplus(self.extent(x)),
        )


def prompts(target_xy, height, width, device):
    """Three prompt channels also identify targets outside an extension crop."""
    yy, xx = torch.meshgrid(
        torch.arange(height, device=device),
        torch.arange(width, device=device),
        indexing="ij",
    )
    dx = (xx[None] - target_xy[:, 0, None, None]) / width
    dy = (yy[None] - target_xy[:, 1, None, None]) / height
    heat = torch.exp(-((dx * width) ** 2 + (dy * height) ** 2) / (2 * 5.0**2))
    return torch.stack([heat, dx.clamp(-4, 4), dy.clamp(-4, 4)], 1)


class TargetVolumeNet(nn.Module):
    """Single target mask per plane, arbitrary odd depth (default three).

    Shared XY encoder/decoder, full-resolution skip, no pooling along z,
    per-pixel depth attention and anisotropic 3D convolutions at the bottleneck.
    Unknown physical z uses plane indices plus an explicit 'unknown' channel.
    """

    def __init__(self, width=32):
        super().__init__()
        self.enc = nn.ModuleList(
            [Block(8, width), Block(width, width * 2), Block(width * 2, width * 4)]
        )
        self.zembed = nn.Sequential(
            nn.Linear(2, width * 4), nn.SiLU(), nn.Linear(width * 4, width * 4)
        )
        self.attn = nn.MultiheadAttention(width * 4, 4, batch_first=True)
        self.depth_conv = nn.Conv3d(width * 4, width * 4, (3, 1, 1), padding=(1, 0, 0))
        self.dec1, self.dec0 = Block(width * 6, width * 2), Block(width * 3, width)
        self.mask, self.soma = nn.Conv2d(width, 1, 1), nn.Conv2d(width, 1, 1)
        self.presence = nn.Linear(width * 4, 1)

    def forward(self, image, target_xy, valid, z_relative, z_known):
        b, z, c, h, w = image.shape
        if c != 3 or z % 2 != 1 or h < 16 or w < 16:
            raise ValueError("Expected B,odd-Z,3,H,W with H,W >= 16")
        plane_valid = valid.flatten(2).any(-1)
        if not plane_valid.any(1).all():
            raise ValueError("Each sample needs a valid plane")
        point = prompts(target_xy, h, w, image.device)[:, None].expand(
            -1, z, -1, -1, -1
        )
        zflag = z_known[:, None, None, None, None].expand(b, z, 1, h, w)
        x = torch.cat(
            [
                image * valid[:, :, None],
                point,
                valid[:, :, None].float(),
                zflag.float(),
            ],
            2,
        )
        x = x.reshape(b * z, 8, h, w)
        skips = []
        for i, block in enumerate(self.enc):
            if i:
                x = F.avg_pool2d(x, 2)
            x = block(x)
            skips.append(x)
        _, d, eh, ew = x.shape
        pos = torch.stack(
            [
                torch.sign(z_relative) * torch.log1p(z_relative.abs()),
                z_known[:, None].expand(b, z).float(),
            ],
            -1,
        )
        volume = x.reshape(b, z, d, eh, ew) + self.zembed(pos)[..., None, None]
        volume = volume * plane_valid[:, :, None, None, None]
        tokens = volume.permute(0, 3, 4, 1, 2).reshape(b * eh * ew, z, d)
        invalid = (~plane_valid)[:, None, :].expand(b, eh * ew, z).reshape(-1, z)
        mixed, _ = self.attn(
            tokens, tokens, tokens, key_padding_mask=invalid, need_weights=False
        )
        volume = (tokens + mixed).reshape(b, eh, ew, z, d).permute(0, 3, 4, 1, 2)
        volume = volume * plane_valid[:, :, None, None, None]
        volume = volume + self.depth_conv(volume.transpose(1, 2)).transpose(1, 2)
        presence = self.presence(volume.mean((-1, -2))).squeeze(-1)
        x = volume.reshape(b * z, d, eh, ew)
        x = self.dec1(
            torch.cat(
                [
                    F.interpolate(
                        x, skips[1].shape[-2:], mode="bilinear", align_corners=False
                    ),
                    skips[1],
                ],
                1,
            )
        )
        x = self.dec0(
            torch.cat(
                [
                    F.interpolate(x, (h, w), mode="bilinear", align_corners=False),
                    skips[0],
                ],
                1,
            )
        )
        return dict(
            mask_logits=self.mask(x).reshape(b, z, h, w),
            soma_logits=self.soma(x).reshape(b, z, h, w),
            presence_logits=presence,
            plane_valid=plane_valid,
        )
