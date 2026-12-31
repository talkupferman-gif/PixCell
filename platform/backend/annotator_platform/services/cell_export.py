"""Export Model-1 boxes into Model-2 cell folders (tight bbox + fixed-size pad)."""

from __future__ import annotations

import io
import json
import uuid
from pathlib import Path
from typing import Any

from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session

from annotator_platform.config import get_settings
from annotator_platform.db.models import SourceStack, StackPlane
from annotator_platform.db.simple_flow import CellSet, DetectionTile
from annotator_platform.services.object_classes import normalize_object_class
from annotator_platform.services.slides import get_slide_service

DEFAULT_CROP_SIZE = 256
DEFAULT_PAD = 255


def _read_region(plane: StackPlane, x0: int, y0: int, x1: int, y1: int) -> Image.Image:
    """Read [x0,y0,x1,y1) from the plane at native resolution."""
    x0 = max(0, min(plane.width, int(x0)))
    y0 = max(0, min(plane.height, int(y0)))
    x1 = max(x0 + 1, min(plane.width, int(x1)))
    y1 = max(y0 + 1, min(plane.height, int(y1)))
    path = Path(plane.absolute_path)
    service = get_slide_service()
    data = service.read_tile(path, 0, x0, y0, x1 - x0, y1 - y0, "png")
    with Image.open(io.BytesIO(data)) as patch:
        return patch.convert("RGB")


def tight_bbox_crop(
    plane: StackPlane,
    box: tuple[int, int, int, int],
    *,
    size: int = DEFAULT_CROP_SIZE,
    pad: int = DEFAULT_PAD,
) -> dict[str, Any]:
    """Crop exactly the bounding box and letterbox into a size×size canvas.

    If the box is larger than ``size``, it is scaled down uniformly to fit.
    Returns image, origin_xy (native coord of output pixel 0,0), paste_xy,
    content_wh, and scale.
    """
    x0, y0, x1, y1 = [int(v) for v in box]
    if x1 <= x0 or y1 <= y0:
        raise ValueError("Invalid box")
    # Clip to plane bounds for the readable content.
    rx0 = max(0, min(plane.width, x0))
    ry0 = max(0, min(plane.height, y0))
    rx1 = max(rx0 + 1, min(plane.width, x1))
    ry1 = max(ry0 + 1, min(plane.height, y1))
    content = _read_region(plane, rx0, ry0, rx1, ry1)

    bw = max(1, x1 - x0)
    bh = max(1, y1 - y0)
    scale = 1.0
    out_w, out_h = bw, bh
    if bw > size or bh > size:
        scale = min(size / bw, size / bh)
        out_w = max(1, int(round(bw * scale)))
        out_h = max(1, int(round(bh * scale)))
        content = content.resize((out_w, out_h), Image.Resampling.BILINEAR)

    paste_x = (size - out_w) // 2
    paste_y = (size - out_h) // 2
    # origin maps output (0,0) back to native coords (including pad).
    # Content at paste maps to source (x0, y0).
    origin_x = int(round(x0 - paste_x / scale)) if scale else x0 - paste_x
    origin_y = int(round(y0 - paste_y / scale)) if scale else y0 - paste_y
    if abs(scale - 1.0) < 1e-9:
        origin_x = x0 - paste_x
        origin_y = y0 - paste_y

    out = Image.new("RGB", (size, size), (pad, pad, pad))
    # If the readable region was clipped vs the nominal box, offset inside content.
    if abs(scale - 1.0) < 1e-9:
        dx = rx0 - x0
        dy = ry0 - y0
        out.paste(content, (paste_x + dx, paste_y + dy))
    else:
        out.paste(content, (paste_x, paste_y))

    return dict(
        image=out,
        origin_xy=[origin_x, origin_y],
        paste_xy=[paste_x, paste_y],
        content_wh=[out_w, out_h],
        scale=scale,
        source_bbox_xyxy=[x0, y0, x1, y1],
    )


def remap_mask_from_centered_crop(
    old_mask: Image.Image,
    *,
    old_origin: list[int],
    bbox: list[int],
    size: int,
    paste_xy: list[int],
    content_wh: list[int],
    scale: float,
) -> Image.Image:
    """Map a mask drawn on an older fixed-size crop onto the tight-bbox canvas."""
    x0, y0, x1, y1 = [int(v) for v in bbox]
    ox, oy = int(old_origin[0]), int(old_origin[1])
    # Where the bbox sat inside the old centered crop.
    sx0 = x0 - ox
    sy0 = y0 - oy
    sx1 = x1 - ox
    sy1 = y1 - oy
    old = old_mask.convert("L")
    # Clip to old mask bounds.
    sx0c = max(0, min(old.width, sx0))
    sy0c = max(0, min(old.height, sy0))
    sx1c = max(sx0c, min(old.width, sx1))
    sy1c = max(sy0c, min(old.height, sy1))
    if sx1c <= sx0c or sy1c <= sy0c:
        return Image.new("L", (size, size), 0)
    region = old.crop((sx0c, sy0c, sx1c, sy1c))
    target_w, target_h = int(content_wh[0]), int(content_wh[1])
    if region.size != (target_w, target_h):
        region = region.resize((target_w, target_h), Image.Resampling.NEAREST)
    out = Image.new("L", (size, size), 0)
    # Account for clipping offset inside the nominal bbox.
    dx = sx0c - sx0
    dy = sy0c - sy0
    if abs(scale - 1.0) < 1e-9:
        out.paste(region, (int(paste_xy[0]) + dx, int(paste_xy[1]) + dy))
    else:
        out.paste(region, (int(paste_xy[0]), int(paste_xy[1])))
    return out


def _planes_for_stack(db: Session, stack_id: str) -> list[StackPlane]:
    return list(
        db.scalars(
            select(StackPlane)
            .where(StackPlane.stack_id == stack_id)
            .order_by(StackPlane.order_index)
        ).all()
    )


def _neighbor_planes(
    planes: list[StackPlane], center: StackPlane
) -> tuple[StackPlane | None, StackPlane | None]:
    center_idx = next(i for i, p in enumerate(planes) if p.id == center.id)
    prev = planes[center_idx - 1] if center_idx > 0 else None
    nxt = planes[center_idx + 1] if center_idx + 1 < len(planes) else None
    if prev and (prev.missing or not prev.absolute_path):
        prev = None
    if nxt and (nxt.missing or not nxt.absolute_path):
        nxt = None
    return prev, nxt


def _write_cell_folder(
    folder: Path,
    *,
    center: StackPlane,
    neighbor_prev: StackPlane | None,
    neighbor_next: StackPlane | None,
    box: tuple[int, int, int, int],
    crop_size: int,
    pad: int,
    source: dict[str, Any],
    label: str,
    preserve_masks: bool = True,
) -> dict[str, Any]:
    images_dir = folder / "images"
    mask_dir = folder / "mask"
    images_dir.mkdir(parents=True, exist_ok=True)
    mask_dir.mkdir(exist_ok=True)

    old_meta = {}
    meta_path = folder / "meta.json"
    if meta_path.is_file():
        try:
            old_meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            old_meta = {}

    plane_files: dict[str, str] = {}
    origins: dict[str, list[int]] = {}
    paste_xy = [0, 0]
    content_wh = [0, 0]
    scale = 1.0

    center_info = tight_bbox_crop(center, box, size=crop_size, pad=pad)
    center_info["image"].save(images_dir / "000.png")
    plane_files["000"] = "images/000.png"
    origins["000"] = center_info["origin_xy"]
    paste_xy = center_info["paste_xy"]
    content_wh = center_info["content_wh"]
    scale = float(center_info["scale"])

    for key, plane in (("-001", neighbor_prev), ("001", neighbor_next)):
        if plane is None:
            continue
        info = tight_bbox_crop(plane, box, size=crop_size, pad=pad)
        info["image"].save(images_dir / f"{key}.png")
        plane_files[key] = f"images/{key}.png"
        origins[key] = info["origin_xy"]

    if preserve_masks:
        old_origin = (old_meta.get("origins") or {}).get("000") or old_meta.get("origin_xy")
        for key in list(plane_files.keys()):
            previous_mask = mask_file(folder, old_meta, key)
            if not previous_mask.is_file() or not old_origin:
                continue
            with Image.open(previous_mask) as old_mask:
                remapped = remap_mask_from_centered_crop(
                    old_mask,
                    old_origin=list(old_origin),
                    bbox=list(box),
                    size=crop_size,
                    paste_xy=paste_xy,
                    content_wh=content_wh,
                    scale=scale,
                )
            remapped.save(previous_mask)

    meta = {
        "format": "astroseg-cell-set",
        "schema_version": 2,
        "crop_mode": "tight_bbox_pad",
        "crop_size": crop_size,
        "pad_value": pad,
        "margin": 0,
        "source_bbox_xyxy": list(box),
        "origin_xy": origins.get("000", [0, 0]),
        "origins": origins,
        "paste_xy": paste_xy,
        "content_wh": content_wh,
        "scale": scale,
        "planes": plane_files,
        "current_mask": old_meta.get("current_mask", {}),
        "mask_versions": old_meta.get("mask_versions", {}),
        "mask_sequence": old_meta.get("mask_sequence", {}),
        "source": source,
        "label": label,
        "object_class": normalize_object_class(
            source.get("object_class") or old_meta.get("object_class")
        ),
        "quality_rating": old_meta.get("quality_rating"),
    }
    meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return meta


def mask_file(folder: Path, meta: dict, plane: str) -> Path:
    current = meta.get("current_mask", {}).get(plane)
    if current:
        if Path(current).name != current:
            raise ValueError("Invalid mask filename")
        return folder / "masks" / plane / current
    return folder / "mask" / f"{plane}.png"


def store_mask(folder: Path, meta: dict, key: str, data: bytes):
    import os
    directory = folder / "masks" / key
    directory.mkdir(parents=True, exist_ok=True)
    versions = meta.setdefault("mask_versions", {}).setdefault(key, [])
    old = mask_file(folder, meta, key)
    if not versions and old.is_file():
        from shutil import copy2
        copy2(old, directory / "v001.png")
        versions.append("v001.png")
    sequence = meta.setdefault("mask_sequence", {})
    sequence[key] = int(sequence.get(key, len(versions))) + 1
    name = f"v{sequence[key]:03d}.png" if data else None
    if name:
        (directory / name).write_bytes(data)
    versions.append(name)
    while len(versions) > 3:
        expired = versions.pop(0)
        if expired:
            (directory / expired).unlink(missing_ok=True)
    meta.setdefault("current_mask", {})[key] = name
    (folder / "mask" / f"{key}.png").unlink(missing_ok=True)
    temp = folder / f".meta-{uuid.uuid4().hex}.json"
    temp.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    os.replace(temp, folder / "meta.json")


def export_tile_boxes_to_cell_sets(
    db: Session,
    tile: DetectionTile,
    boxes: list[dict[str, Any]],
    *,
    crop_size: int = DEFAULT_CROP_SIZE,
    pad: int = DEFAULT_PAD,
) -> list[CellSet]:
    """Write one Model-2 folder per box and register CellSet rows."""
    settings = get_settings()
    stack = db.get(SourceStack, tile.stack_id)
    if not stack:
        raise ValueError("Stack missing")
    planes = _planes_for_stack(db, stack.id)
    center = next((p for p in planes if p.id == tile.plane_id), None)
    if not center or center.missing or not center.absolute_path:
        raise ValueError("Center plane unavailable")
    neighbor_prev, neighbor_next = _neighbor_planes(planes, center)

    root = settings.storage_path("cell_sets") / stack.project_id
    if settings.storage.six_folder_layout:
        root = root / "stacks" / stack.id / "tiles" / tile.id / "stage2"
    existing = {json.loads(row.meta_json or "{}").get("source", {}).get("box_id"): row
                for row in db.scalars(select(CellSet).where(CellSet.source_tile_id == tile.id))}
    root.mkdir(parents=True, exist_ok=True)
    created: list[CellSet] = []

    for box in boxes:
        if box.get("deleted"):
            continue
        x0, y0, x1, y1 = [int(v) for v in box["xyxy"]]
        if x1 <= x0 or y1 <= y0:
            continue
        cell_id = box.get("id") or uuid.uuid4().hex
        if cell_id in existing:
            continue
        row_id = str(uuid.uuid4())
        folder = (settings.storage_path("cell-history") / row_id / uuid.uuid4().hex
                  if settings.storage.six_folder_layout else root / row_id)
        object_class = normalize_object_class(box.get("object_class"))
        noun = "fragment" if object_class == "fragment" else "cell"
        label = f"tile {tile.col},{tile.row} {noun}"
        meta = _write_cell_folder(
            folder,
            center=center,
            neighbor_prev=neighbor_prev,
            neighbor_next=neighbor_next,
            box=(x0, y0, x1, y1),
            crop_size=crop_size,
            pad=pad,
            source={
                "stack_id": stack.id,
                "plane_id": center.id,
                "tile_id": tile.id,
                "box_id": cell_id,
                "object_class": object_class,
            },
            label=label,
            preserve_masks=False,
        )
        row = CellSet(
            id=row_id,
            project_id=stack.project_id,
            path=str(folder),
            source="export",
            source_tile_id=tile.id,
            source_stack_id=stack.id,
            complete=False,
            plane_count=len(meta["planes"]),
            crop_size=crop_size,
            label=label,
            meta_json=json.dumps(meta),
        )
        db.add(row)
        created.append(row)

    db.commit()
    for row in created:
        db.refresh(row)
    return created


def fork_cell_folder(cell, *, recropping=False):
    """Write linked morphology edits to a folder published by the DB commit."""
    import os
    import shutil
    import uuid

    if not cell.source_stack_id and not get_settings().storage.six_folder_layout:
        return
    source = Path(cell.path)
    parent = get_settings().storage_path("cell-history") / cell.id
    parent.mkdir(parents=True, exist_ok=True)
    destination = parent / uuid.uuid4().hex

    def copy_asset(src, dst):
        # Metadata and crops have legacy writers that write in place.
        if not recropping and Path(src).suffix.lower() == ".png":
            try:
                os.link(src, dst)
                return dst
            except OSError:
                pass
        return shutil.copy2(src, dst)

    shutil.copytree(source, destination, copy_function=copy_asset)
    cell.path = str(destination)


def refresh_existing_cell_set(
    db: Session,
    cell: CellSet,
    *,
    crop_size: int = DEFAULT_CROP_SIZE,
    pad: int = DEFAULT_PAD,
) -> dict[str, Any]:
    """Re-crop an existing exported cell folder with tight bbox + pad; remap masks."""
    folder = Path(cell.path)
    meta = json.loads(cell.meta_json or "{}")
    if (folder / "meta.json").is_file():
        meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    bbox = meta.get("source_bbox_xyxy")
    source = meta.get("source") or {}
    stack_id = cell.source_stack_id or source.get("stack_id")
    plane_id = source.get("plane_id")
    if not bbox or not stack_id or not plane_id:
        raise ValueError(f"Cell {cell.id} missing source bbox/plane for refresh")
    planes = _planes_for_stack(db, stack_id)
    center = next((p for p in planes if p.id == plane_id), None)
    if not center or center.missing or not center.absolute_path:
        raise ValueError(f"Center plane missing for cell {cell.id}")
    neighbor_prev, neighbor_next = _neighbor_planes(planes, center)
    fork_cell_folder(cell, recropping=True)
    folder = Path(cell.path)
    new_meta = _write_cell_folder(
        folder,
        center=center,
        neighbor_prev=neighbor_prev,
        neighbor_next=neighbor_next,
        box=tuple(int(v) for v in bbox),  # type: ignore[arg-type]
        crop_size=crop_size,
        pad=pad,
        source=source,
        label=cell.label or meta.get("label") or folder.name,
        preserve_masks=True,
    )
    cell.meta_json = json.dumps(new_meta)
    cell.crop_size = crop_size
    cell.plane_count = len(new_meta["planes"])
    db.commit()
    return new_meta


def refresh_all_exported_cell_sets(
    db: Session,
    *,
    project_id: str | None = None,
    crop_size: int = DEFAULT_CROP_SIZE,
    pad: int = DEFAULT_PAD,
) -> dict[str, int]:
    """Refresh all DB-registered exported cell sets (optionally one project)."""
    query = select(CellSet).where(CellSet.source == "export")
    if project_id:
        query = query.where(CellSet.project_id == project_id)
    rows = list(db.scalars(query).all())
    ok = failed = skipped = 0
    for cell in rows:
        meta = json.loads(cell.meta_json or "{}")
        if (
            meta.get("crop_mode") == "tight_bbox_pad"
            and meta.get("schema_version", 0) >= 2
            and int(meta.get("crop_size") or 0) == int(crop_size)
        ):
            skipped += 1
            continue
        try:
            refresh_existing_cell_set(db, cell, crop_size=crop_size, pad=pad)
            ok += 1
        except Exception:
            failed += 1
    return dict(updated=ok, failed=failed, skipped=skipped, total=len(rows))


def validate_imported_cell_folder(folder: Path) -> dict[str, Any]:
    """Validate a same-size image folder for Model-2 import."""
    folder = folder.resolve()
    if not folder.is_dir():
        raise FileNotFoundError(folder)
    images_dir = folder / "images"
    search = images_dir if images_dir.is_dir() else folder
    files = sorted(
        p
        for p in search.iterdir()
        if p.is_file() and p.suffix.lower() in {".png", ".jpg", ".jpeg", ".tif", ".tiff"}
    )
    if not files:
        raise ValueError("No images found in folder")
    sizes = []
    for p in files:
        with Image.open(p) as img:
            sizes.append(img.size)
    if len(set(sizes)) != 1:
        raise ValueError("All images in a cell folder must be the same size")
    w, h = sizes[0]
    if w != h:
        raise ValueError("Cell images must be square")
    if w < 32 or w > 4096:
        raise ValueError("Cell image size must be 32..4096")

    images_out = folder / "images"
    images_out.mkdir(exist_ok=True)
    plane_files: dict[str, str] = {}
    named = {p.stem: p for p in files}
    if "000" in named:
        order = [k for k in ("-001", "000", "001") if k in named]
        for key in order:
            dest = images_out / f"{key}.png"
            with Image.open(named[key]) as img:
                img.convert("RGB").save(dest)
            plane_files[key] = f"images/{key}.png"
    else:
        keys = ["000", "001", "-001"]
        for i, src in enumerate(files[:3]):
            key = keys[i]
            dest = images_out / f"{key}.png"
            with Image.open(src) as img:
                img.convert("RGB").save(dest)
            plane_files[key] = f"images/{key}.png"

    (folder / "mask").mkdir(exist_ok=True)
    meta = {
        "format": "astroseg-cell-set",
        "schema_version": 2,
        "crop_mode": "import",
        "crop_size": w,
        "pad_value": DEFAULT_PAD,
        "margin": 0,
        "source_bbox_xyxy": [0, 0, w, h],
        "origin_xy": [0, 0],
        "origins": {k: [0, 0] for k in plane_files},
        "paste_xy": [0, 0],
        "content_wh": [w, h],
        "scale": 1.0,
        "planes": plane_files,
        "current_mask": {},
        "source": {"import_path": str(folder)},
    }
    (folder / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return meta
