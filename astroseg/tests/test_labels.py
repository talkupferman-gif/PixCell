"""Tests for 2D label-map import and heuristic somas."""

from __future__ import annotations

from pathlib import Path

import numpy as np

from astroseg.labels import (
    build_targets,
    convert_label_map,
    derive_somas,
    import_label_map,
    label_map_to_masks,
    load_instance_labels,
)


def _toy_label_map() -> np.ndarray:
    labels = np.zeros((32, 32), dtype=np.int32)
    labels[4:12, 4:12] = 1
    labels[18:28, 16:28] = 2
    return labels


def test_label_map_to_masks_splits_ids() -> None:
    masks = label_map_to_masks(_toy_label_map())
    assert masks.shape == (2, 32, 32)
    assert masks.dtype == bool
    assert masks[0].sum() == 64
    assert masks[1].sum() == 120


def test_derive_somas_contained_and_nonempty() -> None:
    masks = label_map_to_masks(_toy_label_map())
    somas = derive_somas(masks, thickness_fraction=0.6)
    assert somas.shape == masks.shape
    assert np.all(somas <= masks)
    assert somas.any(axis=(1, 2)).all()
    assert somas.sum() < masks.sum()


def test_import_label_map_roundtrip(tmp_path: Path) -> None:
    source = tmp_path / "cells.npy"
    output = tmp_path / "cells.npz"
    np.save(source, _toy_label_map())
    import_label_map(source, output, min_area=10, thickness_fraction=0.5)
    masks, somas = load_instance_labels(str(output))
    targets = build_targets(masks, somas)
    assert targets.semantic.shape == (2, 32, 32)
    assert targets.distance.shape[0] == 2


def test_min_area_filters_noise() -> None:
    labels = _toy_label_map()
    labels[0, 0] = 3
    masks, somas = convert_label_map(labels, min_area=5)
    assert masks.shape[0] == 2
    assert somas.shape[0] == 2
