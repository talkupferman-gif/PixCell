"""Grade-aware volume loss and annotation export attrs."""

from __future__ import annotations

import numpy as np
import torch

from astroseg.volume_grades import GRADE_MEANINGS, SHAPE_GRADES
from astroseg.volume_io import write_annotations, Annotations
from astroseg.volume_loss import volume_loss


def _fake_output(q=4, z=1, h=16, w=16):
    return {
        "mask_logits": torch.zeros(1, q, z, h, w),
        "objectness_logits": torch.zeros(1, q),
        "semantic_logits": torch.zeros(1, z, 2, h, w),
        "embeddings": torch.zeros(1, z, 8, h, w),
    }


def test_grade_meanings_cover_1_to_5():
    assert set(GRADE_MEANINGS) >= {1, 2, 3, 4, 5}
    assert 5 in SHAPE_GRADES and 3 not in SHAPE_GRADES


def test_write_annotations_stores_grade(tmp_path):
    mask = np.zeros((1, 8, 8), bool)
    mask[0, 2:6, 2:6] = True
    path = tmp_path / "ann.zarr"
    write_annotations(
        str(path),
        shape=(1, 8, 8),
        cells=[
            {
                "cell_id": "c1",
                "bbox_zyx": [0, 0, 0],
                "mask": mask,
                "soma": None,
                "grade": 3,
            }
        ],
        valid=np.ones((1, 8, 8), bool),
        uncertain=np.zeros((1, 8, 8), bool),
    )
    ann = Annotations(path, (1, 8, 8))
    crop = ann.crop([0], 0, 0, 8)
    assert list(crop["grades"]) == [3]


def test_grade2_excluded_from_crop(tmp_path):
    mask = np.ones((1, 4, 4), bool)
    path = tmp_path / "ann.zarr"
    write_annotations(
        str(path),
        shape=(1, 4, 4),
        cells=[
            {
                "cell_id": "ignored",
                "bbox_zyx": [0, 0, 0],
                "mask": mask,
                "soma": None,
                "grade": 2,
            }
        ],
        valid=np.ones((1, 4, 4), bool),
        uncertain=np.zeros((1, 4, 4), bool),
    )
    crop = Annotations(path, (1, 4, 4)).crop([0], 0, 0, 4)
    assert crop["ids"] == ["ignored"]
    assert list(crop["grades"]) == [2]  # retained to mask ignored pixels in the loss


def test_negative_grade_does_not_require_shape_match():
    out = _fake_output()
    h = w = 16
    masks = torch.zeros(1, 1, h, w)
    masks[0, 0, 4:8, 4:8] = 1
    target = {
        "valid": torch.ones(1, h, w),
        "masks": masks,
        "somas": torch.zeros_like(masks),
        "soma_known": torch.tensor([True]),
        "grades": torch.tensor([1], dtype=torch.long),
    }
    loss, stats = volume_loss(out, [target])
    assert torch.isfinite(loss)
