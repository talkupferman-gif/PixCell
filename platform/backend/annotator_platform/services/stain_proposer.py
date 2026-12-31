"""Frozen DAB stain proposer for whole-cell and fragment boxes.

This is not a trained PixCell model. Thresholds stay fixed. Output is a
proposal list for human review, not a confirmed annotation.
"""

from __future__ import annotations

from typing import Any

import numpy as np
from PIL import Image
from skimage.measure import label, regionprops
from skimage.morphology import closing, disk, opening, remove_small_objects

from annotator_platform.services.object_classes import FRAGMENT, WHOLE_CELL

MIN_AREA = 8
CELL_MIN_AREA = 180
CELL_MIN_SOLIDITY = 0.18
CELL_MAX_ECCENTRICITY = 0.98


def dab_mask(rgb: np.ndarray) -> np.ndarray:
    pix = rgb.astype(np.float32) / 255.0
    red, green, blue = pix[:, :, 0], pix[:, :, 1], pix[:, :, 2]
    brown = (red - blue) + 0.35 * (red - green)
    dark = 1.0 - pix.mean(axis=2)
    mask = (brown > 0.08) & (dark > 0.18) & (red > 0.18) & (blue < 0.72)
    mask = opening(mask, disk(1))
    mask = closing(mask, disk(1))
    return remove_small_objects(mask, max_size=MIN_AREA - 1)


def classify_component(area: int, solidity: float, eccentricity: float) -> str:
    if (
        area >= CELL_MIN_AREA
        and solidity >= CELL_MIN_SOLIDITY
        and eccentricity <= CELL_MAX_ECCENTRICITY
    ):
        return WHOLE_CELL
    return FRAGMENT


def propose_from_image(image: Image.Image) -> list[dict[str, Any]]:
    rgb = np.asarray(image.convert("RGB"))
    labeled = label(dab_mask(rgb), connectivity=2)
    proposals: list[dict[str, Any]] = []
    for region in regionprops(labeled):
        min_row, min_col, max_row, max_col = region.bbox
        proposals.append(
            {
                "xyxy": [int(min_col), int(min_row), int(max_col), int(max_row)],
                "object_class": classify_component(
                    int(region.area), float(region.solidity), float(region.eccentricity)
                ),
                "area_px": int(region.area),
                "score": 1.0,
            }
        )
    proposals.sort(key=lambda row: (row["object_class"] != WHOLE_CELL, -row["area_px"]))
    return proposals
