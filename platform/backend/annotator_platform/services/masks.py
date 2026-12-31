from __future__ import annotations

import io
import json
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw
from skimage.draw import polygon as sk_polygon

from annotator_platform.config import get_settings

NPY_MEDIA_TYPE = "application/x-npy"


def closed_loop_mask(
    points: list[tuple[float, float]],
    origin_x: int,
    origin_y: int,
    width: int,
    height: int,
) -> np.ndarray:
    """Rasterize a closed outline into a boolean mask in local bbox coords."""
    if len(points) < 3:
        raise ValueError("Need at least 3 points")
    ys = np.array([p[1] - origin_y for p in points], dtype=np.float64)
    xs = np.array([p[0] - origin_x for p in points], dtype=np.float64)
    rr, cc = sk_polygon(ys, xs, shape=(height, width))
    mask = np.zeros((height, width), dtype=bool)
    mask[rr, cc] = True
    return mask


def bbox_from_points(
    points: list[tuple[float, float]], pad: int = 1
) -> tuple[int, int, int, int]:
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    x0 = int(np.floor(min(xs))) - pad
    y0 = int(np.floor(min(ys))) - pad
    x1 = int(np.ceil(max(xs))) + pad
    y1 = int(np.ceil(max(ys))) + pad
    return x0, y0, max(1, x1 - x0), max(1, y1 - y0)


def as_mask_array(mask: np.ndarray) -> np.ndarray:
    arr = np.asarray(mask)
    if arr.ndim != 2:
        raise ValueError("Mask must be a 2D array")
    return (arr > 0).astype(np.uint8)


def save_mask_npy(mask: np.ndarray, path: Path) -> None:
    path = Path(path)
    if path.suffix.lower() != ".npy":
        raise ValueError("Masks are stored as .npy")
    path.parent.mkdir(parents=True, exist_ok=True)
    np.save(path, as_mask_array(mask))


def load_mask_npy(path: Path) -> np.ndarray:
    path = Path(path)
    if path.suffix.lower() != ".npy" or not path.is_file():
        raise FileNotFoundError(path)
    arr = np.load(path, allow_pickle=False)
    if arr.ndim != 2:
        raise ValueError("Mask must be a 2D array")
    return arr > 0


def dump_mask_npy(mask: np.ndarray) -> bytes:
    buffer = io.BytesIO()
    np.save(buffer, as_mask_array(mask))
    return buffer.getvalue()


def load_mask_npy_bytes(data: bytes) -> np.ndarray:
    if not data:
        raise ValueError("Empty mask snapshot")
    arr = np.load(io.BytesIO(data), allow_pickle=False)
    if arr.ndim != 2:
        raise ValueError("Mask must be a 2D array")
    return arr > 0


def brush_stroke_mask(
    points: list[tuple[float, float]],
    radius: float,
    origin_x: int,
    origin_y: int,
    width: int,
    height: int,
) -> np.ndarray:
    """Rasterize a constant-radius brush stroke, Cellpose-style."""
    if not points:
        raise ValueError("Need at least 1 brush point")
    radius = max(0.5, float(radius))
    img = Image.new("L", (width, height), 0)
    draw = ImageDraw.Draw(img)
    local = [(p[0] - origin_x, p[1] - origin_y) for p in points]
    if len(local) >= 2:
        draw.line(local, fill=255, width=max(1, int(round(radius * 2))))
    for x, y in local:
        draw.ellipse([x - radius, y - radius, x + radius, y + radius], fill=255)
    return np.array(img) > 0


def branch_trace_mask(
    centerline: list[tuple[float, float]],
    radii: list[float],
    origin_x: int,
    origin_y: int,
    width: int,
    height: int,
) -> np.ndarray:
    """Rasterize a variable-radius centerline into a mask."""
    if len(centerline) < 2:
        raise ValueError("Need at least 2 centerline points")
    if len(radii) != len(centerline):
        raise ValueError("radii must match centerline length")
    img = Image.new("L", (width, height), 0)
    draw = ImageDraw.Draw(img)
    for i in range(len(centerline) - 1):
        x0, y0 = centerline[i][0] - origin_x, centerline[i][1] - origin_y
        x1, y1 = centerline[i + 1][0] - origin_x, centerline[i + 1][1] - origin_y
        r = max(0.5, (radii[i] + radii[i + 1]) / 2)
        draw.line([(x0, y0), (x1, y1)], fill=255, width=max(1, int(round(r * 2))))
        draw.ellipse([x0 - r, y0 - r, x0 + r, y0 + r], fill=255)
    draw.ellipse(
        [
            centerline[-1][0] - origin_x - radii[-1],
            centerline[-1][1] - origin_y - radii[-1],
            centerline[-1][0] - origin_x + radii[-1],
            centerline[-1][1] - origin_y + radii[-1],
        ],
        fill=255,
    )
    return np.array(img) > 0


def mask_storage_path(
    stack_id: str, cell_id: str, plane_id: str, kind: str = "mask"
) -> Path:
    root = get_settings().storage_path("masks") / stack_id / cell_id
    import uuid

    # Plane identity is in the database; repeating UUIDs in filenames can exceed
    # Windows MAX_PATH in a nested project/test directory.
    return root / f"{uuid.uuid4().hex[:16]}_{kind}.npy"


def serialize_points(points: list[tuple[float, float]]) -> str:
    return json.dumps([[float(x), float(y)] for x, y in points])
