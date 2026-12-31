"""Cellpose-SAM adapter for one centered Part-2 crop.

Inference keeps the instance that overlaps the crop center. When Cellpose is not
installed, a deterministic stub writes a center disk so the app loop can be
tested without GPU weights. Set PIXCELL_PART2_STUB=1 to force the stub.
"""

from __future__ import annotations

import os
from pathlib import Path

import numpy as np
from PIL import Image

MIN_WEIGHT_BYTES = 1_000_000
BUILTIN_SEEDS = ("cpsam", "cpsam_v2")
PLACEHOLDER_MARKERS = (
    b"cpsam-seed-placeholder",
    b"pixcell-part2-stub-checkpoint",
    b"pixcell-part2-trained",
)


def stub_enabled() -> bool:
    if os.environ.get("PIXCELL_PART2_STUB", "").strip() in {"1", "true", "yes"}:
        return True
    try:
        import cellpose  # noqa: F401
    except Exception:
        return True
    return False


def keep_center_instance(labels: np.ndarray) -> np.ndarray:
    labels = np.asarray(labels)
    if labels.ndim != 2:
        raise ValueError("Cellpose labels must be a 2D instance map")
    height, width = labels.shape
    cy, cx = height // 2, width // 2
    center_id = int(labels[cy, cx])
    if center_id <= 0:
        ids = [int(v) for v in np.unique(labels) if int(v) > 0]
        if not ids:
            return np.zeros((height, width), dtype=np.uint8)
        best = None
        best_dist = None
        for ident in ids:
            ys, xs = np.where(labels == ident)
            dist = (ys.mean() - cy) ** 2 + (xs.mean() - cx) ** 2
            if best_dist is None or dist < best_dist:
                best_dist = dist
                best = ident
        center_id = int(best)
    return (labels == center_id).astype(np.uint8)


def stub_center_mask(image: np.ndarray) -> np.ndarray:
    """Fallback proposal: a disk around the crop center, clipped to non-pad pixels."""
    rgb = np.asarray(image)
    if rgb.ndim == 3:
        gray = rgb.mean(axis=2)
        height, width = gray.shape
        content = gray < 250
    else:
        height, width = rgb.shape
        content = rgb < 250
    yy, xx = np.ogrid[:height, :width]
    cy, cx = height / 2.0, width / 2.0
    radius = max(8.0, min(height, width) * 0.22)
    disk = (yy - cy) ** 2 + (xx - cx) ** 2 <= radius ** 2
    mask = disk & content
    if not mask.any():
        mask = disk
    return mask.astype(np.uint8)


def load_crop(path: Path) -> np.ndarray:
    with Image.open(path) as image:
        return np.asarray(image.convert("RGB"))


def cellpose_models_dir() -> Path:
    configured = os.environ.get("CELLPOSE_LOCAL_MODELS_PATH", "").strip()
    if configured:
        return Path(configured)
    return Path.home() / ".cellpose" / "models"


def weights_usable(path: str | Path | None) -> bool:
    if not path:
        return False
    candidate = Path(path)
    try:
        if not candidate.is_file() or candidate.stat().st_size < MIN_WEIGHT_BYTES:
            return False
        with candidate.open("rb") as fh:
            head = fh.read(64)
    except OSError:
        return False
    return not any(head.startswith(marker) for marker in PLACEHOLDER_MARKERS)


def resolve_pretrained_model(checkpoint: str | Path | None = None) -> str:
    """Return a Cellpose model name or a real weights path.

    Registry seeds may still point at the 22-byte placeholder written when the
    Part-2 runtime was missing. Cellpose then tries to unpickle that file and
    the GPU job fails. Prefer a usable checkpoint, then cached official seeds.
    """
    if checkpoint:
        raw = str(checkpoint)
        if raw in BUILTIN_SEEDS:
            cached = cellpose_models_dir() / raw
            if weights_usable(cached):
                return str(cached)
            return raw
        if weights_usable(raw):
            return raw
    cache = cellpose_models_dir()
    for name in BUILTIN_SEEDS:
        cached = cache / name
        if weights_usable(cached):
            return str(cached)
    return "cpsam_v2"


def segment_crop(image: np.ndarray, checkpoint: str | Path | None = None) -> np.ndarray:
    image = np.asarray(image)
    if stub_enabled():
        return stub_center_mask(image)
    from cellpose import models

    model = models.CellposeModel(gpu=_cuda(), pretrained_model=resolve_pretrained_model(checkpoint))
    result = model.eval(image)
    labels = result[0] if isinstance(result, (tuple, list)) else result
    return keep_center_instance(np.asarray(labels))


def _cuda() -> bool:
    try:
        import torch

        return bool(torch.cuda.is_available())
    except Exception:
        return False


def iou_dice(pred: np.ndarray, truth: np.ndarray) -> tuple[float, float]:
    a = np.asarray(pred) > 0
    b = np.asarray(truth) > 0
    inter = float(np.logical_and(a, b).sum())
    union = float(np.logical_or(a, b).sum())
    denom = float(a.sum() + b.sum())
    iou = inter / union if union else 1.0
    dice = (2.0 * inter / denom) if denom else 1.0
    return iou, dice


def train_from_pairs(
    pairs: list[tuple[np.ndarray, np.ndarray]],
    output_dir: Path,
    *,
    parent: str | Path | None = None,
    epochs: int = 3,
    learning_rate: float = 1e-5,
    seed: int = 27,
) -> Path:
    """Fine-tune Cellpose-SAM, or write a stub checkpoint when Cellpose is absent."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    checkpoint = output_dir / "cpsam"
    if stub_enabled() or not pairs:
        checkpoint.write_bytes(b"pixcell-part2-stub-checkpoint")
        (output_dir / "stub.json").write_text(
            '{"stub": true, "seed": %d, "epochs": %d}' % (seed, epochs),
            encoding="utf-8",
        )
        return checkpoint
    from cellpose import models, train

    model = models.CellposeModel(gpu=_cuda(), pretrained_model=resolve_pretrained_model(parent))
    images = [pair[0] for pair in pairs]
    labels = [np.asarray(pair[1]) > 0 for pair in pairs]
    train.train_seg(
        model.net,
        train_data=images,
        train_labels=labels,
        n_epochs=int(epochs),
        learning_rate=float(learning_rate),
        save_path=str(output_dir),
        model_name="cpsam",
    )
    saved = output_dir / "models" / "cpsam"
    if saved.is_file():
        return saved
    found = list(output_dir.rglob("cpsam*"))
    if found:
        return found[0]
    checkpoint.write_bytes(b"pixcell-part2-trained")
    return checkpoint
