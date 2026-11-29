"""Deterministic RGB, stain, and texture features for brightfield images."""

from __future__ import annotations

import hashlib
from pathlib import Path

import numpy as np
from scipy import ndimage as ndi
from skimage.color import rgb2lab


def optical_density(rgb: np.ndarray) -> np.ndarray:
    """Return optical density without mutating caller-owned RGB data."""
    values = np.asarray(rgb, dtype=np.float32)[..., :3]
    if values.ndim != 3 or values.shape[-1] != 3:
        raise ValueError("Expected RGB image shaped [H, W, 3]")
    return -np.log10(np.clip(values, 1.0, 255.0) / 255.0)


def robust_normalize(values: np.ndarray, low: float = 1, high: float = 99) -> np.ndarray:
    """Percentile-normalize independent channel-first planes."""
    array = np.asarray(values, dtype=np.float32)
    if array.ndim == 2:
        array = array[None]
    lower = np.percentile(array, low, axis=(-2, -1), keepdims=True)
    upper = np.percentile(array, high, axis=(-2, -1), keepdims=True)
    return np.clip((array - lower) / np.maximum(upper - lower, 1e-6), 0, 1)


def _as_rgb255(rgb: np.ndarray) -> np.ndarray:
    image = np.asarray(rgb)
    if image.ndim != 3 or image.shape[-1] < 3:
        raise ValueError("Input must be an RGB image [H,W,>=3]")
    rgb_float = image[..., :3].astype(np.float32)
    if rgb_float.max() <= 1:
        rgb_float *= 255
    return np.clip(rgb_float, 0, 255)


def _cache_key(rgb: np.ndarray, stain_matrix: np.ndarray | None, use_macenko: bool, scales: tuple[float, ...]) -> str:
    hasher = hashlib.sha1()
    hasher.update(np.ascontiguousarray(rgb).tobytes())
    hasher.update(np.asarray(scales, dtype=np.float32).tobytes())
    hasher.update(b"1" if use_macenko else b"0")
    if stain_matrix is not None:
        hasher.update(np.ascontiguousarray(stain_matrix).tobytes())
    return hasher.hexdigest()


def brightfield_features(
    rgb: np.ndarray,
    scales: tuple[float, ...] = (1, 2, 4),
    stain_matrix: np.ndarray | None = None,
    use_macenko: bool = False,
    cache_dir: str | Path | None = None,
) -> np.ndarray:
    """Return RGB, OD, optional stain, gradient and multiscale Hessian features.

    Channel calculation is deterministic and should happen before geometry
    augmentation. Output is `[C,H,W]` in `[0,1]`.
    """
    cache_path = None
    if cache_dir is not None:
        cache_root = Path(cache_dir)
        cache_root.mkdir(parents=True, exist_ok=True)
        cache_path = cache_root / f"{_cache_key(rgb, stain_matrix, use_macenko, scales)}.npy"
        if cache_path.is_file():
            return np.load(cache_path)

    rgb_float = _as_rgb255(rgb)
    if use_macenko:
        from .stains import macenko_normalize

        rgb_float = macenko_normalize(rgb_float, target_stains=stain_matrix)
    od = optical_density(rgb_float)
    luminance = rgb2lab(rgb_float / 255)[..., 0] / 100
    gy, gx = np.gradient(luminance)
    planes: list[np.ndarray] = [
        *np.moveaxis(rgb_float / 255, -1, 0),
        *np.moveaxis(od, -1, 0),
    ]
    if stain_matrix is not None:
        from .stains import stain_channels

        planes.extend(list(stain_channels(rgb_float, stain_matrix, as_intensity=True)))
    planes.extend((np.hypot(gy, gx), luminance))
    for sigma in scales:
        hyy = ndi.gaussian_filter(luminance, sigma, order=(2, 0))
        hxx = ndi.gaussian_filter(luminance, sigma, order=(0, 2))
        hyx = ndi.gaussian_filter(luminance, sigma, order=(1, 1))
        trace = hxx + hyy
        discriminant = np.sqrt(np.maximum((hxx - hyy) ** 2 + 4 * hyx**2, 0))
        planes.extend(
            (
                -sigma**2 * ndi.gaussian_laplace(luminance, sigma),
                0.5 * (trace - discriminant),
                0.5 * (trace + discriminant),
                discriminant / (np.abs(trace) + discriminant + 1e-6),
            )
        )
    features = robust_normalize(np.stack(planes)).astype(np.float32)
    if cache_path is not None:
        np.save(cache_path, features)
    return features


def _texture_planes(plane: np.ndarray, scales: tuple[float, ...]) -> list[np.ndarray]:
    gy, gx = np.gradient(plane)
    planes: list[np.ndarray] = [np.hypot(gy, gx)]
    for sigma in scales:
        hyy = ndi.gaussian_filter(plane, sigma, order=(2, 0))
        hxx = ndi.gaussian_filter(plane, sigma, order=(0, 2))
        hyx = ndi.gaussian_filter(plane, sigma, order=(1, 1))
        trace = hxx + hyy
        discriminant = np.sqrt(np.maximum((hxx - hyy) ** 2 + 4 * hyx**2, 0))
        planes.extend(
            (
                -sigma**2 * ndi.gaussian_laplace(plane, sigma),
                0.5 * (trace - discriminant),
                0.5 * (trace + discriminant),
                discriminant / (np.abs(trace) + discriminant + 1e-6),
            )
        )
    return planes


def engineered_features(
    rgb: np.ndarray,
    scales: tuple[float, ...] = (1, 2, 4),
    cache_dir: str | Path | None = None,
) -> np.ndarray:
    """Features for fluorescence-like RGB: R=GFAP, G=aux, B=DAPI in ``[0,1]``.

    Stacks the three packed planes plus texture on GFAP (R) and DAPI (B).
    """
    image = np.asarray(rgb, dtype=np.float32)[..., :3]
    if image.max() > 1.5:
        image = image / 255.0
    image = np.clip(image, 0, 1)
    cache_path = None
    if cache_dir is not None:
        cache_root = Path(cache_dir)
        cache_root.mkdir(parents=True, exist_ok=True)
        hasher = hashlib.sha1()
        hasher.update(np.ascontiguousarray(image).tobytes())
        hasher.update(b"engineered")
        hasher.update(np.asarray(scales, dtype=np.float32).tobytes())
        cache_path = cache_root / f"{hasher.hexdigest()}.npy"
        if cache_path.is_file():
            return np.load(cache_path)
    gfap, aux, dapi = image[..., 0], image[..., 1], image[..., 2]
    planes: list[np.ndarray] = [gfap, aux, dapi]
    planes.extend(_texture_planes(gfap, scales))
    planes.extend(_texture_planes(dapi, scales))
    features = robust_normalize(np.stack(planes)).astype(np.float32)
    if cache_path is not None:
        np.save(cache_path, features)
    return features


def model_features(
    rgb: np.ndarray,
    *,
    engineered: bool = True,
    stain_matrix: np.ndarray | None = None,
    use_macenko: bool = False,
    cache_dir: str | Path | None = None,
    scales: tuple[float, ...] = (1, 2, 4),
) -> np.ndarray:
    """Dispatch feature extraction for engineered fluorescence-like or raw brightfield RGB."""
    if engineered:
        return engineered_features(rgb, scales=scales, cache_dir=cache_dir)
    return brightfield_features(
        rgb,
        scales=scales,
        stain_matrix=stain_matrix,
        use_macenko=use_macenko,
        cache_dir=cache_dir,
    )
