"""Manifest construction and robust labelled RGB loading."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

import numpy as np
import tifffile
import torch
from torch.utils.data import Dataset

from .channels import load_engineered_rgb
from .features import model_features
from .labels import build_targets, load_instance_labels

IMAGE_SUFFIXES = {".tif", ".tiff", ".png", ".jpg", ".jpeg", ".bmp", ".npy"}


def read_manifest(path: str | Path) -> list[dict[str, str]]:
    with open(path, newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    required = {"image_id", "image_path", "split", "donor_id"}
    if not rows or not required.issubset(rows[0]):
        raise ValueError(f"Manifest requires {sorted(required)}")
    donor_splits: dict[str, set[str]] = {}
    for row in rows:
        if row["split"] not in {"train", "val", "test"}:
            raise ValueError(f"Invalid split {row['split']!r}")
        donor_splits.setdefault(row["donor_id"], set()).add(row["split"])
    leakage = [donor for donor, splits in donor_splits.items() if len(splits) > 1]
    if leakage:
        raise ValueError(f"Donors cross splits: {leakage}")
    return rows


def write_manifest(path: str | Path, rows: list[dict[str, str]]) -> Path:
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = ["image_id", "image_path", "label_path", "split", "donor_id", "pixel_size_um", "stain_matrix_path"]
    with open(destination, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({key: row.get(key, "") for key in fieldnames})
    return destination


def load_rgb(path: str | Path) -> np.ndarray:
    """Backward-compatible loader: returns engineered fluorescence-like RGB in ``[0,1]``."""
    return load_engineered_rgb(path, modality="auto")


def _pad_to_min(array: np.ndarray, minimum: int) -> np.ndarray:
    """Pad trailing spatial dims so both are at least ``minimum``."""
    height, width = array.shape[-2:]
    pad_y, pad_x = max(0, minimum - height), max(0, minimum - width)
    if pad_y == 0 and pad_x == 0:
        return array
    pads = [(0, 0)] * (array.ndim - 2) + [(0, pad_y), (0, pad_x)]
    return np.pad(array, pads, mode="constant")


def _choose_crop(
    masks: np.ndarray,
    height: int,
    width: int,
    patch_size: int,
    rng: np.random.Generator,
    attempts: int = 16,
) -> tuple[int, int]:
    """Prefer crops that still contain at least one instance."""
    max_top = height - patch_size
    max_left = width - patch_size
    if max_top < 0 or max_left < 0:
        raise ValueError("patch_size exceeds image after padding")
    for _ in range(attempts):
        top = int(rng.integers(0, max_top + 1))
        left = int(rng.integers(0, max_left + 1))
        window = masks[:, top:top + patch_size, left:left + patch_size]
        if window.any():
            return top, left
    return int(rng.integers(0, max_top + 1)), int(rng.integers(0, max_left + 1))


def build_manifest_from_dirs(
    images_dir: str | Path,
    labels_dir: str | Path,
    output: str | Path,
    stain_matrix: str | Path | None = None,
    val_fraction: float = 0.2,
    seed: int = 0,
    donor_ids: dict[str, str] | None = None,
) -> Path:
    """Pair images and labels by stem; write a donor-safe train/val manifest.

    Labels may be ``.npz`` (masks/somas) or raw 2D ``.npy`` maps (converted beside
    the image stem into ``labels_dir`` only if already ``.npz`` — conversion is
    handled by ``fit`` / ``import-labels`` beforehand).
    """
    images_dir, labels_dir = Path(images_dir), Path(labels_dir)
    image_paths = {
        path.stem: path
        for path in sorted(images_dir.iterdir())
        if path.is_file() and path.suffix.lower() in IMAGE_SUFFIXES and not path.name.endswith("_labels.npy")
    }
    label_paths: dict[str, Path] = {}
    for path in sorted(labels_dir.iterdir()):
        if not path.is_file():
            continue
        if path.suffix.lower() == ".npz" or (path.suffix.lower() == ".npy" and path.stem.endswith(".npz") is False):
            # Prefer .npz when both exist.
            stem = path.stem
            if path.suffix.lower() == ".npz" or stem not in label_paths:
                label_paths[stem] = path
    # Upgrade: if both foo.npy and foo.npz exist, keep npz.
    for path in labels_dir.glob("*.npz"):
        label_paths[path.stem] = path

    shared = sorted(set(image_paths) & set(label_paths))
    if not shared:
        raise FileNotFoundError(
            f"No matching image/label stems between {images_dir} and {labels_dir}. "
            f"Images={len(image_paths)} labels={len(label_paths)}"
        )
    rng = np.random.default_rng(seed)
    if donor_ids is not None and any(key not in donor_ids or not donor_ids[key] for key in shared):
        raise ValueError("donor_ids must identify every paired image")
    donors = donor_ids or {key: key for key in shared}
    if donor_ids is None:
        import warnings
        warnings.warn("No donor metadata: image-level split is for smoke tests only", stacklevel=2)
    order = sorted({donors[key] for key in shared})
    rng.shuffle(order)
    n_val = max(1, int(round(len(order) * val_fraction))) if len(order) > 1 else 0
    val_ids = set(order[:n_val])
    stain = str(Path(stain_matrix).resolve()) if stain_matrix else ""
    rows = []
    for image_id in shared:
        label = label_paths[image_id]
        if label.suffix.lower() != ".npz":
            raise ValueError(
                f"Label for {image_id} is {label.name}; convert 2D maps with "
                "`astroseg import-labels` first so label_path points at .npz"
            )
        rows.append(
            {
                "image_id": image_id,
                "image_path": str(image_paths[image_id].resolve()),
                "label_path": str(label.resolve()),
                "split": "val" if donors[image_id] in val_ids else "train",
                "donor_id": donors[image_id],
                "pixel_size_um": "",
                "stain_matrix_path": stain,
            }
        )
    return write_manifest(output, rows)


class AstrocyteDataset(Dataset[dict[str, Any]]):
    def __init__(
        self,
        manifest: str | Path,
        split: str,
        patch_size: int = 512,
        max_instances: int = 48,
        stain_matrix: str | Path | np.ndarray | None = None,
        seed: int = 0,
        use_macenko: bool = False,
        augment: bool = False,
        feature_cache: str | Path | None = None,
        labelled: bool = True,
        modality: str = "auto",
        engineered_features: bool = True,
    ) -> None:
        rows = read_manifest(manifest)
        if labelled:
            self.rows = [row for row in rows if row["split"] == split and row.get("label_path", "")]
            if not self.rows:
                raise ValueError(f"No labelled {split} rows")
        else:
            self.rows = [row for row in rows if row["split"] == split]
            if not self.rows:
                raise ValueError(f"No {split} rows")
        self.patch_size = patch_size
        self.max_instances = max_instances
        self.seed = seed
        self.epoch = 0
        self.use_macenko = use_macenko
        self.augment = augment and split == "train"
        self.feature_cache = feature_cache
        self.labelled = labelled
        self.modality = modality
        self.engineered_features = engineered_features
        if isinstance(stain_matrix, (str, Path)):
            self.stain_matrix = np.load(stain_matrix)
        else:
            self.stain_matrix = stain_matrix

    def __len__(self) -> int:
        return len(self.rows)

    def set_epoch(self, epoch: int) -> None:
        self.epoch = int(epoch)

    def _augment(
        self,
        features: np.ndarray,
        masks: np.ndarray | None,
        somas: np.ndarray | None,
        rng: np.random.Generator,
    ) -> tuple[np.ndarray, np.ndarray | None, np.ndarray | None]:
        if rng.random() < 0.5:
            features = features[:, :, ::-1].copy()
            if masks is not None:
                masks = masks[:, :, ::-1].copy()
                somas = somas[:, :, ::-1].copy()
        if rng.random() < 0.5:
            features = features[:, ::-1, :].copy()
            if masks is not None:
                masks = masks[:, ::-1, :].copy()
                somas = somas[:, ::-1, :].copy()
        k = int(rng.integers(0, 4))
        if k:
            features = np.rot90(features, k, axes=(-2, -1)).copy()
            if masks is not None:
                masks = np.rot90(masks, k, axes=(-2, -1)).copy()
                somas = np.rot90(somas, k, axes=(-2, -1)).copy()
        return features, masks, somas

    def __getitem__(self, index: int) -> dict[str, Any]:
        row = self.rows[index]
        matrix = self.stain_matrix
        if matrix is None and row.get("stain_matrix_path"):
            matrix = np.load(row["stain_matrix_path"])
        features = model_features(
            load_engineered_rgb(row["image_path"], modality=self.modality, stain_matrix=matrix),
            engineered=self.engineered_features,
            stain_matrix=matrix,
            use_macenko=self.use_macenko and not self.engineered_features,
            cache_dir=self.feature_cache,
        )
        rng = np.random.default_rng(np.random.SeedSequence([self.seed, self.epoch, index]))
        if not self.labelled or not row.get("label_path"):
            features = _pad_to_min(features, self.patch_size)
            height, width = features.shape[-2:]
            top = int(rng.integers(0, height - self.patch_size + 1))
            left = int(rng.integers(0, width - self.patch_size + 1))
            features = features[:, top : top + self.patch_size, left : left + self.patch_size]
            features, _, _ = self._augment(features, None, None, rng) if self.augment else (features, None, None)
            return {
                "image": torch.from_numpy(np.ascontiguousarray(features)),
                "masks": torch.zeros((0, self.patch_size, self.patch_size)),
                "distance": torch.zeros((0, self.patch_size, self.patch_size)),
                "gradients": torch.zeros((0, 2, self.patch_size, self.patch_size)),
                "semantic": torch.zeros((2, self.patch_size, self.patch_size)),
                "unlabeled": torch.tensor(1, dtype=torch.bool),
            }

        masks, somas = load_instance_labels(row["label_path"])
        features = _pad_to_min(features, self.patch_size)
        masks = _pad_to_min(masks, self.patch_size)
        somas = _pad_to_min(somas, self.patch_size)
        height, width = masks.shape[-2:]
        if features.shape[-2:] != (height, width):
            raise ValueError(f"Image/label size mismatch for {row['image_id']}")
        top, left = _choose_crop(masks, height, width, self.patch_size, rng)
        features = features[:, top : top + self.patch_size, left : left + self.patch_size]
        masks = masks[:, top : top + self.patch_size, left : left + self.patch_size]
        somas = somas[:, top : top + self.patch_size, left : left + self.patch_size]
        if self.augment:
            features, masks, somas = self._augment(features, masks, somas, rng)
        keep = masks.reshape(len(masks), -1).any(1)
        masks = masks[keep]
        somas = somas[keep]
        if len(masks) > self.max_instances:
            raise ValueError(f"Crop has {len(masks)} instances, exceeds queries={self.max_instances}; reduce crop size or increase queries")
        if len(masks):
            targets = build_targets(masks, somas)
            masks_out, distance, semantic, gradients = (
                targets.masks,
                targets.distance,
                targets.semantic,
                targets.gradients,
            )
        else:
            masks_out = distance = np.zeros((0, self.patch_size, self.patch_size), np.float32)
            gradients = np.zeros((0, 2, self.patch_size, self.patch_size), np.float32)
            semantic = np.zeros((2, self.patch_size, self.patch_size), np.float32)
        return {
            "image": torch.from_numpy(np.ascontiguousarray(features)),
            "masks": torch.from_numpy(np.ascontiguousarray(masks_out)),
            "distance": torch.from_numpy(np.ascontiguousarray(distance)),
            "gradients": torch.from_numpy(np.ascontiguousarray(gradients)),
            "semantic": torch.from_numpy(np.ascontiguousarray(semantic)),
            "unlabeled": torch.tensor(0, dtype=torch.bool),
        }


def collate(batch: list[dict[str, Any]]) -> dict[str, torch.Tensor]:
    maximum = max(item["masks"].shape[0] for item in batch)
    size = batch[0]["image"].shape[-1]

    def pad_hw(name: str) -> torch.Tensor:
        pieces = []
        for item in batch:
            value = item[name]
            if value.shape[0] < maximum:
                filler = torch.zeros((maximum - value.shape[0], size, size), dtype=value.dtype)
                value = torch.cat((value, filler), 0)
            elif maximum == 0:
                value = torch.zeros((0, size, size), dtype=value.dtype)
            pieces.append(value)
        return torch.stack(pieces)

    def pad_gradients() -> torch.Tensor:
        pieces = []
        for item in batch:
            value = item["gradients"]
            if value.shape[0] < maximum:
                filler = torch.zeros((maximum - value.shape[0], 2, size, size), dtype=value.dtype)
                value = torch.cat((value, filler), 0)
            elif maximum == 0:
                value = torch.zeros((0, 2, size, size), dtype=value.dtype)
            pieces.append(value)
        return torch.stack(pieces)

    return {
        "image": torch.stack([item["image"] for item in batch]),
        "semantic": torch.stack([item["semantic"] for item in batch]),
        "masks": pad_hw("masks"),
        "distance": pad_hw("distance"),
        "gradients": pad_gradients(),
        "counts": torch.tensor([item["masks"].shape[0] for item in batch], dtype=torch.long),
        "unlabeled": torch.stack([item["unlabeled"] for item in batch]),
    }
