"""YAML/dataclass training and inference configuration."""

from __future__ import annotations

from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import Any


@dataclass
class TrainConfig:
    patch_size: int = 256
    batch_size: int = 2
    epochs: int = 100
    queries: int = 32
    width: int = 48
    deep: bool = True
    seed: int = 0
    lr: float = 3e-4
    process_weight: float = 2.0
    gradient_weight: float = 0.5
    ema_decay: float = 0.999
    consistency_weight: float = 0.1
    use_macenko: bool = False
    augment: bool = True
    feature_cache: str = ""
    stain_type: str = "H-DAB"
    tile_size: int = 512
    tile_overlap: int = 64
    val_fraction: float = 0.2
    modality: str = "auto"
    engineered_features: bool = True

    @classmethod
    def from_mapping(cls, values: dict[str, Any]) -> "TrainConfig":
        valid = {item.name for item in fields(cls)}
        return cls(**{key: value for key, value in values.items() if key in valid})

    @classmethod
    def load(cls, path: str | Path | None) -> "TrainConfig":
        if path is None:
            return cls()
        text = Path(path).read_text(encoding="utf-8")
        try:
            import yaml
        except ImportError as exc:
            raise RuntimeError("Install PyYAML to use config files: pip install pyyaml") from exc
        data = yaml.safe_load(text) or {}
        if not isinstance(data, dict):
            raise ValueError("config root must be a mapping")
        return cls.from_mapping(data)

    def dump(self, path: str | Path) -> Path:
        destination = Path(path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        try:
            import yaml
        except ImportError:
            destination.write_text(repr(asdict(self)), encoding="utf-8")
            return destination
        destination.write_text(yaml.safe_dump(asdict(self), sort_keys=False), encoding="utf-8")
        return destination
