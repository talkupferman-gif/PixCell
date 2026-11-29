"""Bounded, thread-safe WSI patch sampling for stain estimation."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import tifffile
from skimage.color import rgb2lab


@dataclass(frozen=True)
class PatchFilter:
    """Tissue vs background gates for accepted WSI patches."""

    min_luminance: float = 0.0
    max_luminance: float = 0.85
    min_nonblack: float = 0.5
    min_nonwhite: float = 0.5


def is_tissue_patch(rgb: np.ndarray, filters: PatchFilter | None = None) -> bool:
    """Return whether an RGB patch has enough non-black / non-white tissue."""
    filters = filters or PatchFilter()
    luminance = rgb2lab(np.clip(np.asarray(rgb)[..., :3], 0, 255) / 255.0)[..., 0] / 100.0
    nonblack = float((luminance > filters.min_luminance).mean())
    nonwhite = float((luminance < filters.max_luminance).mean())
    return nonblack >= filters.min_nonblack and nonwhite >= filters.min_nonwhite


def _sample_bounds(length: int, size: int, centre: int, offset: int) -> tuple[int, int]:
    low = max(0, centre - offset)
    high = min(length - size, centre + offset - size)
    if high < low:
        raise ValueError(f"offset={offset} / size={size} incompatible with dimension={length}")
    return low, high


def sample_patches(
    slide_path: str,
    n: int = 1000,
    size: int = 512,
    offset: int = 10_000,
    threshold_values: list[float] | tuple[float, ...] | PatchFilter | None = None,
    max_workers: int = 4,
    attempts_per_patch: int = 100,
    seed: int = 0,
) -> np.ndarray:
    """Sample up to ``n`` valid RGB patches from the central region of a WSI.

    Improvements over the prototype:
    - one OpenSlide handle per worker (thread-safe);
    - fixed attempt budget instead of an infinite reject loop;
    - correct width/height axes for OpenSlide coordinates;
    - reproducible seeding via ``SeedSequence``.
    """
    try:
        import openslide
    except ImportError as exc:
        raise RuntimeError("Install AstroSeg with `.[wsi]` to sample .svs files") from exc

    if isinstance(threshold_values, PatchFilter):
        filters = threshold_values
    elif threshold_values is None:
        filters = PatchFilter()
    else:
        if len(threshold_values) != 4:
            raise ValueError("threshold_values must be [min_lum, max_lum, min_nonblack, min_nonwhite]")
        filters = PatchFilter(*map(float, threshold_values))

    probe = openslide.OpenSlide(slide_path)
    width, height = probe.dimensions
    probe.close()
    x_low, x_high = _sample_bounds(width, size, width // 2, offset)
    y_low, y_high = _sample_bounds(height, size, height // 2, offset)
    seeds = np.random.SeedSequence(seed).spawn(n)

    def one(child: np.random.SeedSequence) -> np.ndarray | None:
        generator = np.random.default_rng(child)
        slide = openslide.OpenSlide(slide_path)
        try:
            for _ in range(attempts_per_patch):
                x = int(generator.integers(x_low, x_high + 1))
                y = int(generator.integers(y_low, y_high + 1))
                patch = np.asarray(slide.read_region((x, y), 0, (size, size)))[..., :3]
                if is_tissue_patch(patch, filters):
                    return patch
        finally:
            slide.close()
        return None

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        patches = [patch for patch in pool.map(one, seeds) if patch is not None]
    if not patches:
        return np.empty((0, size, size, 3), dtype=np.uint8)
    return np.stack(patches, axis=0)


def sample_wsi(
    slide_path: str,
    output: str,
    count: int = 1000,
    size: int = 512,
    offset: int = 10_000,
    attempts_per_patch: int = 100,
    workers: int = 4,
    seed: int = 0,
) -> int:
    """Write valid RGB TIFF patches from a central WSI region; return count kept."""
    patches = sample_patches(
        slide_path,
        n=count,
        size=size,
        offset=offset,
        max_workers=workers,
        attempts_per_patch=attempts_per_patch,
        seed=seed,
    )
    output_path = Path(output)
    output_path.mkdir(parents=True, exist_ok=True)
    for index, patch in enumerate(patches):
        tifffile.imwrite(output_path / f"patch_{index:05d}.tif", patch)
    return int(len(patches))
