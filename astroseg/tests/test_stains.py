"""Unit tests for HSD stain estimation and feature wiring."""

from __future__ import annotations

import numpy as np
import pytest

from astroseg.features import brightfield_features, optical_density
from astroseg.sampling import PatchFilter, is_tissue_patch
from astroseg.stains import (
    LITERATURE_STAINS,
    apply_colour_deconvolution,
    designate_stains,
    estimate_stain_matrix,
    intensity_from_od,
)


def _mix_rgb(matrix: np.ndarray, hema: float, stain: float, size: int = 64) -> np.ndarray:
    """Synthesize an RGB patch from known OD stain vectors."""
    residual = np.cross(matrix[0], matrix[1])
    residual = residual / np.linalg.norm(residual)
    full = np.vstack((matrix[:2], residual))
    concentrations = np.zeros((size, size, 3), dtype=np.float64)
    half = size // 2
    concentrations[:, :half, 0] = hema
    concentrations[:, half:, 1] = stain
    # OD rows satisfy od = c @ M, matching apply_colour_deconvolution (stains as rows).
    od = concentrations @ full
    rgb = intensity_from_od(od)
    return np.clip(rgb, 0, 255).astype(np.uint8)


def test_optical_density_does_not_mutate_input() -> None:
    rgb = np.zeros((4, 4, 3), dtype=np.float32)
    optical_density(rgb)
    assert np.all(rgb == 0)


def test_designate_stains_orders_h_dab() -> None:
    shuffled = LITERATURE_STAINS[[2, 0]]
    ordered = designate_stains(shuffled, stain_type="H-DAB")
    assert ordered.shape == (3, 3)
    assert np.allclose(ordered[0], LITERATURE_STAINS[0] / np.linalg.norm(LITERATURE_STAINS[0]), atol=1e-6)
    assert np.allclose(ordered[1], LITERATURE_STAINS[2] / np.linalg.norm(LITERATURE_STAINS[2]), atol=1e-6)


def test_apply_roundtrip_recovers_concentrations() -> None:
    matrix = designate_stains(LITERATURE_STAINS[[0, 2]], stain_type="H-DAB")
    rgb = _mix_rgb(matrix, hema=0.4, stain=0.6, size=32)
    recovered = apply_colour_deconvolution(rgb, matrix)
    left, right = recovered[:, :16, :], recovered[:, 16:, :]
    assert left[..., 0].mean() > right[..., 0].mean()
    assert right[..., 1].mean() > left[..., 1].mean()
    assert left[..., 0].mean() == pytest.approx(0.4, abs=0.05)
    assert right[..., 1].mean() == pytest.approx(0.6, abs=0.05)


def test_estimate_stain_matrix_on_synthetic_h_dab() -> None:
    truth = designate_stains(LITERATURE_STAINS[[0, 2]], stain_type="H-DAB")
    patches = np.stack(
        [_mix_rgb(truth, hema=0.35 + 0.05 * (i % 3), stain=0.45 + 0.05 * (i % 2), size=48) for i in range(8)],
        axis=0,
    )
    matrix = estimate_stain_matrix(patches, stain_type="H-DAB", max_workers=2, top_percentile=50.0, seed=1)
    assert matrix.shape == (3, 3)
    assert np.linalg.norm(matrix[0] - truth[0]) < 0.35
    assert np.linalg.norm(matrix[1] - truth[1]) < 0.35


def test_brightfield_features_include_stain_channels() -> None:
    matrix = designate_stains(LITERATURE_STAINS[[0, 2]], stain_type="H-DAB")
    rgb = _mix_rgb(matrix, 0.4, 0.5, size=32)
    base = brightfield_features(rgb)
    with_stains = brightfield_features(rgb, stain_matrix=matrix)
    assert with_stains.shape[0] == base.shape[0] + 3
    assert with_stains.min() >= 0 and with_stains.max() <= 1


def test_is_tissue_patch_rejects_white() -> None:
    white = np.full((32, 32, 3), 255, dtype=np.uint8)
    tissue = _mix_rgb(designate_stains(LITERATURE_STAINS[[0, 2]], stain_type="H-DAB"), 0.5, 0.5, size=32)
    assert not is_tissue_patch(white, PatchFilter())
    assert is_tissue_patch(tissue, PatchFilter())
