"""Incremental Part-2 cell-set sync when a Part-1 tile is marked complete."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from annotator_platform.db.simple_flow import CellSet, DetectionTile
from annotator_platform.services.object_classes import normalize_object_class
from annotator_platform.services.cell_export import (
    DEFAULT_CROP_SIZE,
    DEFAULT_PAD,
    export_tile_boxes_to_cell_sets,
    refresh_existing_cell_set,
)


def _box_id(box: dict) -> str | None:
    return box.get("id")


def _xyxy(box: dict) -> list[int]:
    return [int(v) for v in box["xyxy"]]


def _same_geometry(meta: dict, box: dict, crop_size: int) -> bool:
    stored = meta.get("source_bbox_xyxy")
    if not stored:
        return False
    current = _xyxy(box)
    if [int(v) for v in stored] != current:
        return False
    if int(meta.get("crop_size") or 0) not in (0, crop_size):
        return False
    return True


def _delete_cell_set(db: Session, cell: CellSet) -> None:
    folder = Path(cell.path) if cell.path else None
    db.delete(cell)
    db.flush()
    if folder and folder.is_dir():
        shutil.rmtree(folder, ignore_errors=True)
    # Best-effort: clear history parent for this cell id
    try:
        from annotator_platform.config import get_settings

        history = get_settings().storage_path("cell-history") / cell.id
        if history.is_dir():
            shutil.rmtree(history, ignore_errors=True)
    except Exception:
        pass


def sync_tile_on_complete(
    db: Session,
    tile: DetectionTile,
    boxes: list[dict[str, Any]],
    *,
    crop_size: int = DEFAULT_CROP_SIZE,
    pad: int = DEFAULT_PAD,
) -> dict[str, Any]:
    """Keep unchanged exports, refresh modified, delete gone, create new."""
    active = [b for b in boxes if not b.get("deleted") and b.get("id") and b.get("xyxy")]
    by_id = {_box_id(b): b for b in active}

    existing_rows = list(db.scalars(select(CellSet).where(CellSet.source_tile_id == tile.id)))
    existing: dict[str, CellSet] = {}
    for row in existing_rows:
        meta = json.loads(row.meta_json or "{}")
        box_id = (meta.get("source") or {}).get("box_id")
        if box_id:
            existing[box_id] = row

    deleted = refreshed = kept = 0
    # Gone
    for box_id, row in list(existing.items()):
        if box_id not in by_id:
            _delete_cell_set(db, row)
            existing.pop(box_id, None)
            deleted += 1

    # Modified vs unchanged
    for box_id, box in by_id.items():
        row = existing.get(box_id)
        if not row:
            continue
        meta = json.loads(row.meta_json or "{}")
        if (Path(row.path) / "meta.json").is_file():
            try:
                meta = json.loads((Path(row.path) / "meta.json").read_text(encoding="utf-8"))
            except OSError:
                pass
        same_class = normalize_object_class(meta.get("object_class")) == normalize_object_class(
            box.get("object_class")
        )
        if _same_geometry(meta, box, crop_size) and same_class:
            kept += 1
            continue
        if _same_geometry(meta, box, crop_size) and not same_class:
            meta["object_class"] = normalize_object_class(box.get("object_class"))
            row.meta_json = json.dumps(meta)
            if (Path(row.path) / "meta.json").is_file():
                (Path(row.path) / "meta.json").write_text(
                    json.dumps(meta, indent=2), encoding="utf-8"
                )
            kept += 1
            continue
        # Update stored bbox then refresh crop / remap masks
        meta.setdefault("source", {})["box_id"] = box_id
        meta["source"]["object_class"] = normalize_object_class(box.get("object_class"))
        meta["object_class"] = normalize_object_class(box.get("object_class"))
        meta["source_bbox_xyxy"] = _xyxy(box)
        row.meta_json = json.dumps(meta)
        if (Path(row.path) / "meta.json").is_file():
            (Path(row.path) / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
        refresh_existing_cell_set(db, row, crop_size=crop_size, pad=pad)
        refreshed += 1

    # New boxes — reuse exporter which skips existing box_ids
    created_rows = export_tile_boxes_to_cell_sets(db, tile, active, crop_size=crop_size, pad=pad)
    return dict(
        deleted=deleted,
        refreshed=refreshed,
        kept=kept,
        created=len(created_rows),
        cell_sets=created_rows,
    )
