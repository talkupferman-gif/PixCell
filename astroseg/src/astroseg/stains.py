"""HSD colour deconvolution for brightfield H&E / H-DAB slides.

Adapted from the working WSI prototype with safer numerics, named thresholds,
bounded clustering, and literature-based stain ordering.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Literal

import numpy as np
from skimage.color import rgb2lab
from sklearn.cluster import MiniBatchKMeans

from .features import optical_density

StainType = Literal["H&E", "H-DAB"]

# Ruifrok & Johnston (2001) optical-density vectors used only for ordering.
LITERATURE_STAINS = np.array(
    [
        [0.65, 0.70, 0.29],  # Hematoxylin
        [0.07, 0.99, 0.11],  # Eosin
        [0.27, 0.57, 0.78],  # DAB
    ],
    dtype=np.float64,
)


def chromaticity(rgb: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Return HSD chromaticity planes decoupled from optical density."""
    od = optical_density(rgb)
    od_mean = np.maximum(od.mean(axis=-1), 1e-10)
    cx = od[..., 0] / od_mean - 1.0
    cy = (od[..., 1] - od[..., 2]) / (np.sqrt(3.0) * od_mean)
    return cx, cy


def intensity_from_od(values: np.ndarray) -> np.ndarray:
    """Map optical density back to an 8-bit-like intensity scale."""
    return 255.0 * (10.0 ** (-np.asarray(values, dtype=np.float64)))


def _tissue_mask(rgb: np.ndarray, max_luminance: float) -> np.ndarray:
    luminance = rgb2lab(np.clip(np.asarray(rgb)[..., :3], 0, 255) / 255.0)[..., 0] / 100.0
    return luminance < max_luminance


def _finite_pairs(cx: np.ndarray, cy: np.ndarray, mask: np.ndarray) -> np.ndarray:
    points = np.column_stack((cx[mask], cy[mask])).astype(np.float64, copy=False)
    return points[np.isfinite(points).all(axis=1)]


def detect_stains(
    image: np.ndarray,
    n_stains: int = 2,
    threshold_value: float = 0.8,
    max_pixels: int = 50_000,
    seed: int = 0,
) -> np.ndarray:
    """Estimate stain chromaticity centres for one RGB patch via MiniBatch K-Means."""
    if n_stains < 1:
        raise ValueError("n_stains must be >= 1")
    cx, cy = chromaticity(image)
    points = _finite_pairs(cx, cy, _tissue_mask(image, threshold_value))
    if len(points) < n_stains:
        raise ValueError(f"Need at least {n_stains} tissue pixels; found {len(points)}")
    if len(points) > max_pixels:
        rng = np.random.default_rng(seed)
        points = points[rng.choice(len(points), size=max_pixels, replace=False)]
    model = MiniBatchKMeans(n_clusters=n_stains, random_state=seed, n_init=3, batch_size=min(4096, len(points)))
    return model.fit(points).cluster_centers_


def _rgb_from_chromaticity(cx: np.ndarray, cy: np.ndarray) -> np.ndarray:
    red = cx + 1.0
    green = 0.5 * (2.0 - cx + np.sqrt(3.0) * cy)
    blue = 0.5 * (2.0 - cx - np.sqrt(3.0) * cy)
    return np.column_stack((red, green, blue))


def _normalise_rows(matrix: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    return matrix / np.maximum(norms, 1e-12)


def _with_residual(stains: np.ndarray) -> np.ndarray:
    if stains.shape[0] != 2:
        return stains
    residual = np.cross(stains[0], stains[1])
    residual = residual / max(np.linalg.norm(residual), 1e-12)
    return np.vstack((stains, residual))


def colour_deconvolution(
    images: np.ndarray,
    n_stains: int = 2,
    threshold_value: float = 0.85,
    max_workers: int = 4,
    top_percentile: float = 95.0,
    seed: int = 0,
) -> np.ndarray:
    """Estimate a slide-level OD deconvolution matrix from representative patches.

    For two-stain slides, only the best-separated patch estimates (by default the
    top 5%) contribute to the final centres, then an orthogonal residual is added.
    """
    stack = np.asarray(images)
    if stack.ndim == 3:
        stack = stack[None]
    if stack.ndim != 4 or stack.shape[-1] < 3:
        raise ValueError("images must be shaped [N,H,W,3] or [H,W,3]")

    def one(index: int) -> np.ndarray:
        return detect_stains(stack[index], n_stains=n_stains, threshold_value=threshold_value, seed=seed + index)

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        centres = list(pool.map(one, range(len(stack))))

    centres_array = np.asarray(centres, dtype=np.float64)
    if centres_array.ndim != 3 or centres_array.shape[-1] != 2:
        raise ValueError("each patch must yield chromaticity centres shaped [n_stains, 2]")

    if n_stains == 2 and len(centres_array) >= 4:
        distances = np.linalg.norm(centres_array[:, 0] - centres_array[:, 1], axis=1)
        keep = distances >= np.percentile(distances, top_percentile)
        if int(keep.sum()) < max(2, n_stains):
            keep = distances >= np.median(distances)
        selected = centres_array[keep].reshape(-1, 2)
    else:
        selected = centres_array.reshape(-1, 2)

    model = MiniBatchKMeans(
        n_clusters=n_stains,
        random_state=seed,
        n_init=3,
        batch_size=min(1024, max(len(selected), 1)),
    )
    stains = model.fit(selected).cluster_centers_
    matrix = _normalise_rows(_rgb_from_chromaticity(stains[:, 0], stains[:, 1]))
    return _with_residual(matrix).astype(np.float64)


def estimate_stain_matrix(
    images: np.ndarray,
    stain_type: StainType = "H-DAB",
    n_stains: int = 2,
    threshold_value: float = 0.85,
    max_workers: int = 4,
    top_percentile: float = 95.0,
    seed: int = 0,
) -> np.ndarray:
    """Estimate and literature-order a 3x3 OD matrix for a brightfield slide."""
    matrix = colour_deconvolution(
        images,
        n_stains=n_stains,
        threshold_value=threshold_value,
        max_workers=max_workers,
        top_percentile=top_percentile,
        seed=seed,
    )
    return designate_stains(matrix, stain_type=stain_type)


def designate_stains(matrix: np.ndarray, stain_type: StainType = "H&E") -> np.ndarray:
    """Reorder stain rows to [hematoxylin, counterstain, residual]."""
    matrix = np.asarray(matrix, dtype=np.float64)
    if matrix.ndim != 2 or matrix.shape[1] != 3:
        raise ValueError("matrix must be shaped [K, 3]")
    stain_rows = _normalise_rows(matrix[:2] if matrix.shape[0] >= 2 else matrix)
    refs = _normalise_rows(LITERATURE_STAINS)
    hema_index = int(np.argmin(np.linalg.norm(stain_rows - refs[0], axis=1)))
    target = refs[1] if stain_type == "H&E" else refs[2]
    counter_scores = np.linalg.norm(stain_rows - target, axis=1)
    counter_scores[hema_index] = np.inf
    counter_index = int(np.argmin(counter_scores))
    ordered = np.vstack((stain_rows[hema_index], stain_rows[counter_index]))
    return _with_residual(ordered)


def apply_colour_deconvolution(image: np.ndarray, matrix: np.ndarray) -> np.ndarray:
    """Project an RGB image into stain OD space with shape [H, W, C].

    ``matrix`` stores stain optical-density vectors as rows (hematoxylin,
    counterstain, residual). Concentrations satisfy ``od = matrix.T @ c``.
    """
    rgb = np.asarray(image)[..., :3]
    height, width = rgb.shape[:2]
    od = optical_density(rgb).reshape(-1, 3).T
    matrix = np.asarray(matrix, dtype=np.float64)
    if matrix.shape != (3, 3):
        raise ValueError("deconvolution matrix must be 3x3")
    concentrations = np.linalg.solve(matrix.T, od).T.reshape(height, width, 3)
    return concentrations.astype(np.float32)


def stain_channels(rgb: np.ndarray, matrix: np.ndarray, as_intensity: bool = True) -> np.ndarray:
    """Return ordered stain planes as `[C,H,W]`, optionally inverted to intensity."""
    concentrations = apply_colour_deconvolution(rgb, matrix)
    if as_intensity:
        concentrations = intensity_from_od(concentrations).astype(np.float32) / 255.0
    return np.moveaxis(concentrations, -1, 0).astype(np.float32)


def macenko_normalize(
    rgb: np.ndarray,
    target_stains: np.ndarray | None = None,
    luminosity_threshold: float = 0.8,
    angular_percentile: float = 1.0,
) -> np.ndarray:
    """Macenko stain normalization toward a target 2-stain OD basis.

    Default target is literature hematoxylin + DAB. Returns float RGB in ``[0, 255]``.
    """
    image = np.asarray(rgb)[..., :3].astype(np.float64)
    if image.max() <= 1:
        image *= 255.0
    flat = optical_density(image).reshape(-1, 3)
    luminance = rgb2lab(np.clip(image, 0, 255) / 255.0)[..., 0].reshape(-1) / 100.0
    tissue = (luminance < luminosity_threshold) & np.isfinite(flat).all(axis=1)
    if int(tissue.sum()) < 32:
        return image.astype(np.float32)
    _, _, vh = np.linalg.svd(flat[tissue], full_matrices=False)
    basis = vh[:2].copy()
    basis[basis[:, 0] < 0] *= -1
    projected = flat[tissue] @ basis.T
    angles = np.arctan2(projected[:, 1], projected[:, 0])
    low, high = np.percentile(angles, [angular_percentile, 100 - angular_percentile])
    source = _normalise_rows(
        np.vstack(
            (
                np.cos(low) * basis[0] + np.sin(low) * basis[1],
                np.cos(high) * basis[0] + np.sin(high) * basis[1],
            )
        )
    )
    target = _normalise_rows(LITERATURE_STAINS[[0, 2]] if target_stains is None else np.asarray(target_stains)[:2])
    concentrations = np.linalg.lstsq(source.T, flat.T, rcond=None)[0]
    max_c = np.percentile(concentrations[:, tissue], 99, axis=1, keepdims=True)
    concentrations = concentrations / np.maximum(max_c, 1e-6)
    od_norm = (target.T @ concentrations).T.reshape(image.shape)
    return np.clip(intensity_from_od(od_norm), 0, 255).astype(np.float32)
