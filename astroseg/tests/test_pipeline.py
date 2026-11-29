"""End-to-end smoke test for the fit pipeline."""

from __future__ import annotations

from pathlib import Path

import numpy as np

from astroseg.pipeline import make_smoke_dataset, smoke_test


def test_smoke_fit_runs(tmp_path: Path) -> None:
    checkpoint = smoke_test(tmp_path / "smoke", epochs=1)
    assert checkpoint.is_file()
    state = __import__("torch").load(checkpoint, map_location="cpu", weights_only=False)
    assert state["input_channels"] > 0
    pred_dir = tmp_path / "smoke" / "predictions"
    assert any(pred_dir.glob("*.npz"))


def test_make_smoke_dataset_shapes(tmp_path: Path) -> None:
    images, labels = make_smoke_dataset(tmp_path, n_images=2, size=64, seed=1)
    assert len(list(images.glob("*.tif"))) == 2
    from astroseg.labels import load_cellpose_label_map
    label = load_cellpose_label_map(next(labels.glob("*.npy")))
    assert label.ndim == 2 and label.max() >= 1
