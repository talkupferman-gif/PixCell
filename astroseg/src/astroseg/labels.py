"""Overlap-capable annotation validation and per-cell distance targets."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
from scipy import ndimage as ndi


@dataclass(frozen=True)
class InstanceTargets:
    masks: np.ndarray
    somas: np.ndarray
    distance: np.ndarray
    semantic: np.ndarray
    gradients: np.ndarray


def validate_instances(masks: np.ndarray, somas: np.ndarray, require_soma: bool = True) -> None:
    if masks.ndim != 3 or masks.shape != somas.shape or masks.shape[0] == 0:
        raise ValueError("masks and somas must be matching non-empty [N,H,W] arrays")
    if not np.all(somas <= masks):
        raise ValueError("Somas must be contained by their matching masks")
    if np.any(~masks.reshape(masks.shape[0], -1).any(1)):
        raise ValueError("Empty cell mask")
    if require_soma and np.any(~somas.reshape(somas.shape[0], -1).any(1)):
        raise ValueError("Each instance requires one non-empty soma")


def load_instance_labels(path: str) -> tuple[np.ndarray, np.ndarray]:
    with np.load(path, allow_pickle=False) as archive:
        if not {"masks", "somas"}.issubset(archive.files):
            raise ValueError(f"{path} must contain masks and somas")
        masks, somas = archive["masks"].astype(bool), archive["somas"].astype(bool)
    validate_instances(masks, somas, require_soma=False)
    return masks, somas


def label_map_to_masks(label_map: np.ndarray, min_area: int = 1) -> np.ndarray:
    """Convert a 2D ID map (0=background, 1..N=cells) into boolean masks `[N,H,W]`."""
    labels = np.asarray(label_map)
    if labels.ndim != 2:
        raise ValueError(f"label_map must be 2D; got shape {labels.shape}")
    ids = np.unique(labels)
    ids = ids[ids != 0]
    masks = []
    for cell_id in ids:
        mask = labels == cell_id
        if int(mask.sum()) >= min_area:
            masks.append(mask)
    if not masks:
        raise ValueError("label_map contains no foreground instances meeting min_area")
    return np.stack(masks, axis=0)


def derive_somas(masks: np.ndarray, thickness_fraction: float = 0.6) -> np.ndarray:
    """Heuristic somas: thickest interior of each mask via distance transform.

    Pixels with EDT >= ``thickness_fraction * max(EDT)`` are kept. If that is
    empty (degenerate mask), the single farthest interior pixel is used. These
    are provisional stand-ins until real soma / nucleus annotations exist.
    """
    if not 0.0 < thickness_fraction <= 1.0:
        raise ValueError("thickness_fraction must be in (0, 1]")
    masks = np.asarray(masks, bool)
    if masks.ndim != 3 or masks.shape[0] == 0:
        raise ValueError("masks must be a non-empty [N,H,W] array")
    somas = np.zeros_like(masks, dtype=bool)
    for index, mask in enumerate(masks):
        edt = ndi.distance_transform_edt(mask)
        peak = float(edt.max())
        if peak <= 0:
            raise ValueError(f"mask {index} has no interior (empty after EDT)")
        soma = edt >= thickness_fraction * peak
        if not soma.any():
            soma = edt == peak
        somas[index] = soma
    return somas


def convert_label_map(
    label_map: np.ndarray,
    min_area: int = 1,
    thickness_fraction: float = 0.6,
) -> tuple[np.ndarray, np.ndarray]:
    """2D label map → validated ``(masks, somas)`` with derived somas."""
    masks = label_map_to_masks(label_map, min_area=min_area)
    somas = derive_somas(masks, thickness_fraction=thickness_fraction)
    validate_instances(masks, somas, require_soma=False)
    return masks, somas


def save_instance_labels(path: str | Path, masks: np.ndarray, somas: np.ndarray) -> Path:
    """Write ``masks`` / ``somas`` to a compressed ``.npz``."""
    validate_instances(masks, somas, require_soma=False)
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(destination, masks=masks.astype(bool), somas=somas.astype(bool))
    return destination


def import_label_map(
    source: str | Path,
    output: str | Path,
    min_area: int = 1,
    thickness_fraction: float = 0.6,
) -> Path:
    """Load a 2D ``.npy`` label map and write training-ready ``.npz`` labels."""
    label_map = np.load(source, allow_pickle=False)
    masks, somas = convert_label_map(label_map, min_area=min_area, thickness_fraction=thickness_fraction)
    return save_instance_labels(output, masks, somas)


def load_cellpose_label_map(path: str | Path) -> np.ndarray:
    """Extract the 2D instance ID map from a Cellpose ``*_seg.npy`` file."""
    raw = np.load(path, allow_pickle=True)
    payload = raw.item() if getattr(raw, "dtype", None) == object else raw
    if isinstance(payload, dict):
        if "masks" not in payload:
            raise ValueError(f"{path} Cellpose archive lacks 'masks'")
        return np.asarray(payload["masks"])
    if getattr(payload, "ndim", 0) == 2:
        return np.asarray(payload)
    raise ValueError(f"Unrecognized Cellpose label format in {path}")


def import_cellpose_seg(
    source: str | Path,
    output: str | Path,
    min_area: int = 1,
    thickness_fraction: float = 0.6,
) -> Path:
    """Convert Cellpose ``*_seg.npy`` → AstroSeg ``masks``/``somas`` ``.npz``."""
    label_map = load_cellpose_label_map(source)
    masks, somas = convert_label_map(label_map, min_area=min_area, thickness_fraction=thickness_fraction)
    return save_instance_labels(output, masks, somas)


def import_any_labels(
    source: str | Path,
    output: str | Path,
    min_area: int = 1,
    thickness_fraction: float = 0.6,
) -> Path:
    """Import plain 2D maps, Cellpose seg archives, or existing ``.npz`` labels."""
    source = Path(source)
    if source.suffix.lower() == ".npz":
        masks, somas = load_instance_labels(str(source))
        return save_instance_labels(output, masks, somas)
    # Cellpose uses allow_pickle object dicts.
    try:
        probe = np.load(source, allow_pickle=True)
        if getattr(probe, "dtype", None) == object or source.name.endswith("_seg.npy"):
            return import_cellpose_seg(source, output, min_area=min_area, thickness_fraction=thickness_fraction)
    except Exception:
        pass
    return import_label_map(source, output, min_area=min_area, thickness_fraction=thickness_fraction)


def build_targets(masks: np.ndarray, somas: np.ndarray) -> InstanceTargets:
    """Create distance fields, Omnipose-style gradients, and union semantics."""
    masks, somas = np.asarray(masks, bool), np.asarray(somas, bool)
    validate_instances(masks, somas, require_soma=False)
    distance = np.stack([ndi.distance_transform_edt(mask) for mask in masks]).astype(np.float32)
    peaks = np.maximum(distance.reshape(len(distance), -1).max(1), 1)
    distance = distance / peaks[:, None, None]
    gradients = []
    for field, mask in zip(distance, masks, strict=True):
        gy, gx = np.gradient(field)
        gradients.append(np.stack((gy * mask, gx * mask), axis=0))
    semantic = np.stack((somas.any(0), (masks & ~somas).any(0))).astype(np.float32)
    return InstanceTargets(
        masks.astype(np.float32),
        somas.astype(np.float32),
        distance,
        semantic,
        np.stack(gradients).astype(np.float32),
    )
