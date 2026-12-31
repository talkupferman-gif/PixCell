"""Filesystem contracts for Part-2 models and train workspaces."""

from __future__ import annotations

from pathlib import Path

from annotator_platform.services.part1.paths import (
    dated_train_label,
    models_part2_root,
    project_root,
    validate_model_name,
)
from annotator_platform.config import get_settings


def train_part2_root() -> Path:
    settings = get_settings()
    if settings.storage.six_folder_layout:
        return project_root() / "train" / "part2"
    return settings.storage_root / "train" / "part2"


def model_dir(name: str) -> Path:
    return models_part2_root() / validate_model_name(name)


def seed_runtime_root() -> Path | None:
    settings = get_settings()
    configured = settings.astroseg.detector_runtime_root or settings.astroseg.detector_model_root
    if not configured:
        return None
    return Path(configured).resolve() / "part2-cellpose"


__all__ = [
    "dated_train_label",
    "model_dir",
    "models_part2_root",
    "seed_runtime_root",
    "train_part2_root",
    "validate_model_name",
]
