"""Overlapping native-resolution tile grids for Model-1 box annotation."""

from __future__ import annotations

import math
from dataclasses import dataclass


DEFAULT_TILE_SIZE = 4096
DEFAULT_OVERLAP = 512


@dataclass(frozen=True)
class TileSpec:
    col: int
    row: int
    x: int
    y: int
    width: int
    height: int


def build_tile_grid(
    width: int,
    height: int,
    tile_size: int = DEFAULT_TILE_SIZE,
    overlap: int = DEFAULT_OVERLAP,
) -> list[TileSpec]:
    if width < 1 or height < 1:
        raise ValueError("Plane dimensions must be positive")
    if tile_size < 256 or tile_size > 8192:
        raise ValueError("tile_size must be between 256 and 8192")
    if overlap < 0 or overlap >= tile_size:
        raise ValueError("overlap must be >= 0 and < tile_size")

    step = tile_size - overlap
    tiles: list[TileSpec] = []
    n_cols = 1 if width <= tile_size else 1 + math.ceil((width - tile_size) / step)
    n_rows = 1 if height <= tile_size else 1 + math.ceil((height - tile_size) / step)
    for row in range(n_rows):
        for col in range(n_cols):
            if width <= tile_size:
                x = 0
            elif col == n_cols - 1:
                x = max(0, width - tile_size)
            else:
                x = col * step
            if height <= tile_size:
                y = 0
            elif row == n_rows - 1:
                y = max(0, height - tile_size)
            else:
                y = row * step
            w = min(tile_size, width - x)
            h = min(tile_size, height - y)
            tiles.append(TileSpec(col=col, row=row, x=x, y=y, width=w, height=h))
    return tiles
