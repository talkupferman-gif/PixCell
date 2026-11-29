"""Tests for upgraded architecture helpers and strong methods."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import torch

from astroseg.config import TrainConfig
from astroseg.labels import convert_label_map, build_targets
from astroseg.losses import SetInstanceLoss
from astroseg.model import QueryAstroSeg
from astroseg.stains import LITERATURE_STAINS, designate_stains, macenko_normalize
from astroseg.tiling import generate_tiles, stitch_mean


def test_model_outputs_gradients() -> None:
    model = QueryAstroSeg(8, width=16, queries=4, deep=False)
    out = model(torch.randn(1, 8, 64, 64))
    assert out["gradients"].shape == (1, 4, 2, 64, 64)
    assert out["distance"].shape == (1, 4, 64, 64)


def test_loss_with_gradients() -> None:
    criterion = SetInstanceLoss(process_weight=2.0, gradient_weight=0.5)
    output = {
        "semantic_logits": torch.zeros(1, 2, 32, 32),
        "objectness_logits": torch.zeros(1, 4),
        "mask_logits": torch.zeros(1, 4, 32, 32),
        "distance": torch.zeros(1, 4, 32, 32),
        "gradients": torch.zeros(1, 4, 2, 32, 32),
    }
    mask = torch.zeros(1, 1, 32, 32)
    mask[0, 0, 8:16, 8:16] = 1
    target = {
        "semantic": torch.zeros(1, 2, 32, 32),
        "masks": mask,
        "distance": mask.clone(),
        "gradients": torch.zeros(1, 1, 2, 32, 32),
        "counts": torch.tensor([1]),
    }
    loss = criterion(output, target)
    assert torch.isfinite(loss)


def test_build_targets_includes_gradients() -> None:
    labels = np.zeros((32, 32), dtype=np.int32)
    labels[4:14, 4:14] = 1
    masks, somas = convert_label_map(labels)
    targets = build_targets(masks, somas)
    assert targets.gradients.shape == (1, 2, 32, 32)


def test_macenko_normalize_shape() -> None:
    matrix = designate_stains(LITERATURE_STAINS[[0, 2]], stain_type="H-DAB")
    rgb = np.full((48, 48, 3), 220, dtype=np.uint8)
    rgb[10:30, 10:30] = (120, 80, 40)
    out = macenko_normalize(rgb, target_stains=matrix[:2])
    assert out.shape == rgb.shape


def test_tile_stitch_roundtrip() -> None:
    image = np.random.rand(3, 100, 90).astype(np.float32)
    tiles = generate_tiles(image.shape[-2:], tile_size=64, overlap=16)
    patches = [image[:, t.y : t.y + t.height, t.x : t.x + t.width] for t in tiles]
    rebuilt = stitch_mean(patches, tiles, image.shape[-2:])
    assert rebuilt.shape == image.shape
    assert np.allclose(rebuilt, image, atol=1e-5)


def test_config_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / "cfg.yaml"
    TrainConfig(width=24, use_macenko=True).dump(path)
    loaded = TrainConfig.load(path)
    assert loaded.width == 24
    assert loaded.use_macenko is True
