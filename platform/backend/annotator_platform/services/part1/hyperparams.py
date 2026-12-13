"""Part-1 training hyperparameter schema and defaults (family-aware)."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

# Every knob the Part-1 train worker accepts, with UI-friendly metadata.
_FIELDS = [
    {"key": "epochs", "type": "int", "min": 1, "max": 500, "default": 3, "label": "Epochs"},
    {"key": "lr", "type": "float", "min": 1e-7, "max": 1.0, "default": 2e-5, "label": "Learning rate"},
    {"key": "batch_size", "type": "int", "min": 1, "max": 64, "default": 4, "label": "Batch size"},
    {"key": "imgsz", "type": "int", "min": 320, "max": 1280, "default": 640, "label": "Image size"},
    {"key": "weight_decay", "type": "float", "min": 0.0, "max": 0.1, "default": 0.0005, "label": "Weight decay"},
    {"key": "patience", "type": "int", "min": 0, "max": 100, "default": 10, "label": "Early-stop patience (0=off)"},
    {"key": "workers", "type": "int", "min": 0, "max": 16, "default": 2, "label": "DataLoader workers"},
    {"key": "seed", "type": "int", "min": 0, "max": 2_147_483_647, "default": 42, "label": "Random seed"},
    {"key": "val_fraction", "type": "float", "min": 0.05, "max": 0.5, "default": 0.2, "label": "Validation fraction"},
    {"key": "augment", "type": "bool", "default": True, "label": "Data augmentation"},
    {"key": "augment_flip", "type": "bool", "default": True, "label": "Flip / mirror"},
    {"key": "augment_rot90", "type": "bool", "default": True, "label": "90° rotations"},
    {"key": "augment_scale", "type": "bool", "default": True, "label": "Mild scale jitter"},
    {"key": "augment_brightness", "type": "bool", "default": True, "label": "Mild brightness jitter"},
]

_FAMILY_OVERRIDES: dict[str, dict[str, Any]] = {
    "bbbc-yolov5": {"epochs": 5, "lr": 1e-5},
    "yolo11": {"epochs": 3, "lr": 2e-5},
    "rtdetr": {"epochs": 3, "lr": 1e-5, "batch_size": 2},
    "rfdetr-small": {"epochs": 3, "lr": 1e-5, "batch_size": 2},
}


def schema_for_family(family: str) -> list[dict[str, Any]]:
    overrides = _FAMILY_OVERRIDES.get(family, {})
    fields = deepcopy(_FIELDS)
    for field in fields:
        if field["key"] in overrides:
            field["default"] = overrides[field["key"]]
    return fields


def defaults_for_family(family: str) -> dict[str, Any]:
    return {f["key"]: f["default"] for f in schema_for_family(family)}


def merge_hyperparameters(family: str, user: dict[str, Any] | None) -> dict[str, Any]:
    merged = defaults_for_family(family)
    if not user:
        return merged
    allowed = {f["key"]: f for f in schema_for_family(family)}
    for key, value in user.items():
        if key not in allowed:
            continue
        meta = allowed[key]
        if meta["type"] == "bool":
            merged[key] = bool(value)
        elif meta["type"] == "int":
            merged[key] = int(value)
        else:
            merged[key] = float(value)
        if "min" in meta and merged[key] < meta["min"]:
            merged[key] = meta["min"]
        if "max" in meta and merged[key] > meta["max"]:
            merged[key] = meta["max"]
    return merged
