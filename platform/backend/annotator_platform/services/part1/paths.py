"""Filesystem contracts for Part-1 models, train workspaces, and infer runs."""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

from annotator_platform.config import get_settings

_SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def project_root() -> Path:
    """Cluster six-folder root when configured; else storage parent."""
    settings = get_settings()
    if settings.storage.six_folder_layout:
        return settings.storage_root.parent
    root = settings.astroseg.detector_model_root
    if root:
        return Path(root).resolve().parent
    return settings.storage_root


def models_part1_root() -> Path:
    settings = get_settings()
    if settings.storage.six_folder_layout:
        return project_root() / "models" / "part1"
    configured = settings.astroseg.detector_model_root
    if configured:
        return Path(configured).resolve() / "part1"
    return settings.storage_root / "models" / "part1"


def models_part2_root() -> Path:
    return models_part1_root().parent / "part2"


def train_part1_root() -> Path:
    settings = get_settings()
    if settings.storage.six_folder_layout:
        return project_root() / "train" / "part1"
    return settings.storage_root / "train" / "part1"


def dated_train_label(label: str) -> str:
    stamp = datetime.utcnow().strftime("%Y-%m-%d_%H%M")
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", (label or "train").strip())[:80] or "train"
    return f"{stamp}_{safe}"


def train_run_dir(label: str) -> Path:
    path = train_part1_root() / dated_train_label(label)
    path.mkdir(parents=True, exist_ok=True)
    return path


def part1_run_dir(run_id: str) -> Path:
    settings = get_settings()
    if settings.storage.six_folder_layout:
        base = settings.storage_path("part1_runs")
    else:
        base = settings.storage_root / "part1_runs"
    path = base / run_id
    path.mkdir(parents=True, exist_ok=True)
    return path


def validate_model_name(name: str) -> str:
    name = (name or "").strip()
    if not _SAFE_NAME.match(name):
        raise ValueError(
            "Model name must start with a letter or digit and use only letters, digits, . _ -"
        )
    if name in {"part1", "part2", "whole-cell-v1", "published"}:
        raise ValueError("Reserved model name")
    return name


def model_dir(name: str) -> Path:
    return models_part1_root() / validate_model_name(name)


def seed_runtime_root() -> Path | None:
    settings = get_settings()
    configured = settings.astroseg.detector_model_root or settings.astroseg.detector_runtime_root
    if not configured:
        return None
    return Path(configured).resolve() / "whole-cell-v1"
