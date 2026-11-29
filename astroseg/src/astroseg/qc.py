"""Lightweight QC overlays for brightfield predictions."""

from __future__ import annotations

from pathlib import Path

import numpy as np


def save_overlay(
    rgb: np.ndarray,
    masks: np.ndarray,
    output: str | Path,
    semantic: np.ndarray | None = None,
    alpha: float = 0.45,
) -> Path:
    """Write an RGB PNG with instance contours / translucent masks."""
    try:
        import matplotlib.pyplot as plt
        from matplotlib import cm
    except ImportError as exc:
        raise RuntimeError("matplotlib is required for QC overlays") from exc

    image = np.asarray(rgb)[..., :3].astype(np.float32)
    if image.max() <= 1:
        image = image * 255.0
    image = np.clip(image, 0, 255).astype(np.uint8)
    canvas = image.astype(np.float32) / 255.0
    if masks.ndim == 2:
        masks = masks[None]
    colors = cm.tab20(np.linspace(0, 1, max(len(masks), 1)))
    for index, mask in enumerate(masks):
        color = colors[index % len(colors), :3]
        canvas[mask.astype(bool)] = (1 - alpha) * canvas[mask.astype(bool)] + alpha * color
    fig, axes = plt.subplots(1, 2 if semantic is not None else 1, figsize=(10, 5), squeeze=False)
    axes[0, 0].imshow(canvas)
    axes[0, 0].set_title(f"instances ({len(masks)})")
    axes[0, 0].axis("off")
    if semantic is not None:
        if semantic.ndim == 3 and semantic.shape[0] >= 2:
            panel = np.zeros((*semantic.shape[-2:], 3), dtype=np.float32)
            panel[..., 0] = semantic[0]
            panel[..., 1] = semantic[1]
            axes[0, 1].imshow(np.clip(panel, 0, 1))
        else:
            axes[0, 1].imshow(semantic[0] if semantic.ndim == 3 else semantic, cmap="magma")
        axes[0, 1].set_title("semantic")
        axes[0, 1].axis("off")
    destination = Path(output)
    destination.parent.mkdir(parents=True, exist_ok=True)
    fig.tight_layout()
    fig.savefig(destination, dpi=120)
    plt.close(fig)
    return destination
