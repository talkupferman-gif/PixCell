"""Overlapping tile generation and probability stitching."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class Tile:
    y: int
    x: int
    height: int
    width: int


def _starts(length: int, size: int, stride: int) -> list[int]:
    if length <= size:
        return [0]
    starts = list(range(0, length - size + 1, stride))
    final = length - size
    if starts[-1] != final:
        starts.append(final)
    return starts


def generate_tiles(shape: tuple[int, int], tile_size: int = 512, overlap: int = 64) -> list[Tile]:
    """Row-major tiles covering ``shape=(H,W)`` with optional overlap."""
    overlap = min(max(0, overlap), max(0, tile_size - 1))
    height, width = shape
    patch_h, patch_w = min(tile_size, height), min(tile_size, width)
    stride = max(1, tile_size - overlap)
    return [
        Tile(y=y, x=x, height=patch_h, width=patch_w)
        for y in _starts(height, patch_h, min(stride, patch_h))
        for x in _starts(width, patch_w, min(stride, patch_w))
    ]


def extract_tile(array: np.ndarray, tile: Tile) -> np.ndarray:
    return array[..., tile.y : tile.y + tile.height, tile.x : tile.x + tile.width]


def stitch_mean(
    tiles: list[np.ndarray],
    coords: list[Tile],
    shape: tuple[int, int],
) -> np.ndarray:
    """Average overlapping channel-first tiles into ``[C,H,W]``."""
    if len(tiles) != len(coords) or not tiles:
        raise ValueError("tiles and coords must be non-empty and aligned")
    channels = tiles[0].shape[0]
    accumulator = np.zeros((channels, *shape), dtype=np.float64)
    weights = np.zeros(shape, dtype=np.float64)
    for patch, tile in zip(tiles, coords, strict=True):
        accumulator[:, tile.y : tile.y + tile.height, tile.x : tile.x + tile.width] += patch
        weights[tile.y : tile.y + tile.height, tile.x : tile.x + tile.width] += 1.0
    if np.any(weights == 0):
        raise ValueError("tiles do not cover the full image")
    return (accumulator / weights[None]).astype(np.float32)
