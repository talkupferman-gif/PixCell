"""Part-2 Cellpose-SAM fine-tune knobs."""

from __future__ import annotations

from typing import Any

SCHEMA = [
    {"key": "epochs", "type": "int", "default": 3, "label": "Epochs", "help": "Fine-tune epochs from the parent checkpoint.", "min": 1, "max": 200},
    {"key": "lr", "type": "float", "default": 0.00001, "label": "Learning rate", "help": "Cellpose-SAM fine-tune learning rate.", "min": 0.0000001, "max": 0.01},
    {"key": "seed", "type": "int", "default": 27, "label": "Seed", "help": "Random seed for the donor or cell split.", "min": 0, "max": 999999},
    {"key": "val_fraction", "type": "float", "default": 0.2, "label": "Validation fraction", "help": "Held-out fraction used for the test summary.", "min": 0.05, "max": 0.5},
]


def schema() -> list[dict[str, Any]]:
    return [dict(row) for row in SCHEMA]


def defaults() -> dict[str, Any]:
    return {row["key"]: row["default"] for row in SCHEMA}


def merge(overrides: dict[str, Any] | None) -> dict[str, Any]:
    merged = defaults()
    for key, value in (overrides or {}).items():
        if key in merged:
            merged[key] = value
    return merged
