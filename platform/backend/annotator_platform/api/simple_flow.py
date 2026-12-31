"""Simple Model-1 tile boxes + Model-2 cell-folder morphology APIs."""

from __future__ import annotations

import base64
import hashlib
import tempfile
import os
import io
import json
import math
import uuid

import numpy as np
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from PIL import Image, ImageDraw
from pydantic import BaseModel, Field
from sqlalchemy import select, update, text
from sqlalchemy.orm import Session

from annotator_platform.config import get_settings
from annotator_platform.db.models import ProjectMember, SourceStack, StackPlane, User
from annotator_platform.db.session import get_db
from annotator_platform.db.simple_flow import CellSet, DetectionTile, StackTrash
from annotator_platform.services.auth import GUEST_USERNAME, get_current_user
from annotator_platform.services.cell_export import (
    fork_cell_folder,
    mask_file,
    store_mask,
    validate_imported_cell_folder,
)
from annotator_platform.services.detection_tiles import (
    DEFAULT_OVERLAP,
    DEFAULT_TILE_SIZE,
    build_tile_grid,
)
from annotator_platform.services.jobs import create_and_submit_job
from annotator_platform.services.paths import resolve_under_permitted
from annotator_platform.services.simple_datasets import (
    build_detector_dataset,
    build_segmenter_dataset,
)
from annotator_platform.services.object_classes import normalize_object_class
from annotator_platform.services.slides import get_slide_service
from annotator_platform.services.stain_proposer import propose_from_image

from .routes import authorize_request

router = APIRouter(dependencies=[Depends(authorize_request)])


def _membership_stack(db: Session, stack_id: str, user: User) -> SourceStack:
    stack = db.get(SourceStack, stack_id)
    if not stack or not db.scalar(
        select(ProjectMember).where(
            ProjectMember.project_id == stack.project_id,
            ProjectMember.user_id == user.id,
        )
    ):
        raise HTTPException(403, "Stack membership required")
    return stack


def _membership_project(db: Session, project_id: str, user: User) -> None:
    if not db.scalar(
        select(ProjectMember).where(
            ProjectMember.project_id == project_id,
            ProjectMember.user_id == user.id,
        )
    ):
        raise HTTPException(403, "Project membership required")


def _tile_dict(tile: DetectionTile) -> dict[str, Any]:
    native_boxes = json.loads(tile.boxes_json or "[]")
    local_boxes = []
    for box in native_boxes:
        if box.get("deleted"):
            continue
        x0, y0, x1, y1 = box["xyxy"]
        tx, ty = box.get("target_xy") or [(x0 + x1) / 2, (y0 + y1) / 2]
        local_boxes.append(
            {
                **box,
                "xyxy": [x0 - tile.x, y0 - tile.y, x1 - tile.x, y1 - tile.y],
                "target_xy": [tx - tile.x, ty - tile.y],
                "object_class": normalize_object_class(box.get("object_class")),
            }
        )
    return dict(
        id=tile.id,
        stack_id=tile.stack_id,
        plane_id=tile.plane_id,
        col=tile.col,
        row=tile.row,
        x=tile.x,
        y=tile.y,
        width=tile.width,
        height=tile.height,
        tile_size=tile.tile_size,
        overlap=tile.overlap,
        complete=tile.complete,
        version=tile.version,
        boxes=local_boxes,
        updated_at=tile.updated_at.isoformat() if tile.updated_at else None,
    )


def _cell_dict(cell: CellSet) -> dict[str, Any]:
    meta = json.loads(cell.meta_json or "{}")
    rating = meta.get("quality_rating", None)
    if rating is not None:
        try:
            rating = int(rating)
        except (TypeError, ValueError):
            rating = None
    return dict(
        id=cell.id,
        project_id=cell.project_id,
        path=cell.path,
        source=cell.source,
        source_tile_id=cell.source_tile_id,
        source_stack_id=cell.source_stack_id,
        complete=cell.complete,
        plane_count=cell.plane_count,
        crop_size=cell.crop_size,
        label=cell.label,
        planes=list((meta.get("planes") or {}).keys()),
        quality_rating=rating,
        object_class=normalize_object_class(meta.get("object_class")),
        created_at=cell.created_at.isoformat() if cell.created_at else None,
        updated_at=cell.updated_at.isoformat() if cell.updated_at else None,
    )


@router.get("/stacks/{stack_id}/planes/{plane_id}/detection-tiles")
def list_or_create_tiles(
    stack_id: str,
    plane_id: str,
    tile_size: int = DEFAULT_TILE_SIZE,
    overlap: int = DEFAULT_OVERLAP,
    summary: bool = False,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    stack = _membership_stack(db, stack_id, user)
    plane = db.get(StackPlane, plane_id)
    if not plane or plane.stack_id != stack.id:
        raise HTTPException(404, "Plane not found")
    if plane.missing or plane.width < 1 or plane.height < 1:
        raise HTTPException(422, "Plane is not readable")
    try:
        specs = build_tile_grid(plane.width, plane.height, tile_size, overlap)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc

    scope = (
        DetectionTile.stack_id == stack_id, DetectionTile.plane_id == plane_id,
        DetectionTile.tile_size == tile_size, DetectionTile.overlap == overlap,
    )
    existing = set(db.execute(select(DetectionTile.col, DetectionTile.row).where(*scope)))
    created = 0
    for spec in specs:
        if user.username == GUEST_USERNAME or (spec.col, spec.row) in existing:
            continue
        row = DetectionTile(
            stack_id=stack_id,
            plane_id=plane_id,
            col=spec.col,
            row=spec.row,
            x=spec.x,
            y=spec.y,
            width=spec.width,
            height=spec.height,
            tile_size=tile_size,
            overlap=overlap,
        )
        db.add(row)
        created += 1
    if created:
        db.commit()

    if summary and db.get_bind().dialect.name == "sqlite":
        columns = [getattr(DetectionTile, key) for key in (
            "id", "stack_id", "plane_id", "col", "row", "x", "y", "width", "height",
            "tile_size", "overlap", "complete", "version",
        )]
        counts = text("(SELECT n FROM tile_box_counts WHERE id=detection_tiles.id) AS box_count")
        tiles = [dict(row) for row in db.execute(select(*columns, counts).where(*scope)
                 .order_by(DetectionTile.row, DetectionTile.col)).mappings()]
    else:
        tiles = [_tile_dict(row) for row in db.scalars(select(DetectionTile).where(*scope)
                 .order_by(DetectionTile.row, DetectionTile.col))]
    return dict(
        plane_id=plane_id,
        width=plane.width,
        height=plane.height,
        tile_size=tile_size,
        overlap=overlap,
        guidance="Aim for dense fields (~100+ cells per tile). Adjust tile size if fields look empty.",
        tiles=tiles,
        complete_count=sum(1 for t in tiles if t["complete"]),
    )


@router.get("/detection-tiles/{tile_id}")
def get_tile(
    tile_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    tile = db.get(DetectionTile, tile_id)
    if not tile:
        raise HTTPException(404)
    _membership_stack(db, tile.stack_id, user)
    plane = db.get(StackPlane, tile.plane_id)
    return {**_tile_dict(tile), "image_path": plane.absolute_path if plane else None}


@router.get("/detection-tiles/{tile_id}/image")
def tile_image(
    tile_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    tile = db.get(DetectionTile, tile_id)
    if not tile:
        raise HTTPException(404)
    _membership_stack(db, tile.stack_id, user)
    plane = db.get(StackPlane, tile.plane_id)
    if not plane or not plane.absolute_path:
        raise HTTPException(404, "Plane path missing")
    service = get_slide_service()
    data = service.read_tile(
        Path(plane.absolute_path),
        0,
        tile.x,
        tile.y,
        tile.width,
        tile.height,
        "jpeg",
    )
    return Response(content=data, media_type="image/jpeg")


@router.post("/detection-tiles/{tile_id}/propose-stain")
def propose_stain(
    tile_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Run the frozen DAB proposer on one tile. Results are unreviewed proposals."""
    tile = db.get(DetectionTile, tile_id)
    if not tile:
        raise HTTPException(404)
    _membership_stack(db, tile.stack_id, user)
    if tile.complete:
        raise HTTPException(409, "Tile is complete; reopen it before proposing objects")
    plane = db.get(StackPlane, tile.plane_id)
    if not plane or not plane.absolute_path:
        raise HTTPException(404, "Plane path missing")
    service = get_slide_service()
    data = service.read_tile(
        Path(plane.absolute_path),
        0,
        tile.x,
        tile.y,
        tile.width,
        tile.height,
        "png",
    )
    image = Image.open(io.BytesIO(data)).convert("RGB")
    proposals = propose_from_image(image)
    return dict(
        tile_id=tile.id,
        proposer="frozen-dab-connected-components",
        proposals=proposals,
        whole_cell=sum(1 for row in proposals if row["object_class"] == "whole_cell"),
        fragment=sum(1 for row in proposals if row["object_class"] == "fragment"),
    )


class BoxIn(BaseModel):
    id: str | None = None
    xyxy: list[float] = Field(min_length=4, max_length=4)
    target_xy: list[float] | None = None
    deleted: bool = False
    object_class: str | None = None


class BoxesPut(BaseModel):
    boxes: list[BoxIn]
    base_version: int = Field(ge=0)


@router.put("/detection-tiles/{tile_id}/boxes")
def put_boxes(
    tile_id: str,
    body: BoxesPut,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    tile = db.get(DetectionTile, tile_id)
    if not tile:
        raise HTTPException(404)
    _membership_stack(db, tile.stack_id, user)
    if tile.complete:
        raise HTTPException(409, "Tile is complete; reopen it before editing boxes")
    if body.base_version != tile.version:
        raise HTTPException(409, "Tile changed; reload before saving")
    cleaned = []
    originals = {b["id"]: b for b in json.loads(tile.boxes_json)}
    for box in body.boxes:
        x0, y0, x1, y1 = [float(v) for v in box.xyxy]
        if x1 <= x0 or y1 <= y0:
            raise HTTPException(422, "Invalid box")
        # Client sends tile-local coordinates; persist native slide coordinates.
        nx0, ny0 = tile.x + x0, tile.y + y0
        nx1, ny1 = tile.x + x1, tile.y + y1
        # No soma marking: the target point is the box centre. A legacy box that was not
        # resized or moved keeps the point it already has.
        target = [(nx0 + nx1) / 2, (ny0 + ny1) / 2]
        previous = originals.get(box.id) if box.id else None
        if previous and previous.get("target_xy") and all(
            math.isclose(float(a), float(b), abs_tol=1e-6) for a, b in zip(previous["xyxy"], (nx0, ny0, nx1, ny1))
        ):
            target = [float(previous["target_xy"][0]), float(previous["target_xy"][1])]
        previous_class = (previous or {}).get("object_class")
        cleaned.append(
            dict(
                id=box.id or uuid.uuid4().hex,
                xyxy=[nx0, ny0, nx1, ny1],
                target_xy=[float(target[0]), float(target[1])],
                deleted=bool(box.deleted),
                object_class=normalize_object_class(box.object_class or previous_class),
                **{key: originals[box.id][key] for key in ("source_run", "source_model", "proposal_id")
                   if key in originals.get(box.id, {})},
            )
        )
    retained = {b["id"] for b in cleaned}
    cleaned.extend({**b, "deleted": True} for key, b in originals.items()
                   if key not in retained and b.get("proposal_id") is not None)
    result = db.execute(update(DetectionTile).where(
        DetectionTile.id == tile_id, DetectionTile.version == body.base_version,
        DetectionTile.complete == False,
    ).values(boxes_json=json.dumps(cleaned), version=body.base_version+1, updated_at=datetime.utcnow()))
    if not result.rowcount:
        db.rollback()
        raise HTTPException(409, "Tile changed; reload before saving")
    bounds = {box["id"]: box["xyxy"] for box in cleaned if not box["deleted"]}
    changed = {key for key, old in originals.items() if bounds.get(key) != old["xyxy"]}
    if changed:
        for cell in db.scalars(select(CellSet).where(CellSet.source_tile_id == tile.id)):
            if json.loads(cell.meta_json or "{}").get("source", {}).get("box_id") in changed:
                db.delete(cell)  # saved stack history can still reference its immutable files
    db.commit()
    db.refresh(tile)
    return _tile_dict(tile)


@router.post("/detection-tiles/{tile_id}/complete")
def complete_tile(
    tile_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    tile = db.get(DetectionTile, tile_id)
    if not tile:
        raise HTTPException(404)
    _membership_stack(db, tile.stack_id, user)
    db.execute(update(DetectionTile).where(DetectionTile.id == tile.id).values(complete=True, updated_at=datetime.utcnow()))
    db.refresh(tile)
    boxes = [b for b in json.loads(tile.boxes_json or "[]") if not b.get("deleted")]
    try:
        from annotator_platform.services.part1.sync_complete import sync_tile_on_complete

        sync = sync_tile_on_complete(db, tile, boxes)
        db.commit()
        created = sync.get("cell_sets") or []
    except Exception as exc:
        db.rollback()
        raise HTTPException(500, f"Export to Model-2 folders failed: {exc}") from exc
    return dict(
        tile=_tile_dict(tile),
        exported_cell_sets=[_cell_dict(c) for c in created],
        sync={k: sync[k] for k in ("deleted", "refreshed", "kept", "created") if k in sync},
    )


@router.post("/detection-tiles/{tile_id}/reopen")
def reopen_tile(
    tile_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    tile = db.get(DetectionTile, tile_id)
    if not tile:
        raise HTTPException(404)
    _membership_stack(db, tile.stack_id, user)
    tile.complete = False
    tile.updated_at = datetime.utcnow()
    db.commit()
    return _tile_dict(tile)


@router.get("/projects/{project_id}/detection-tiles/complete")
def list_complete_tiles(
    project_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    _membership_project(db, project_id, user)
    stacks = list(
        db.scalars(select(SourceStack).where(SourceStack.project_id == project_id, SourceStack.id.not_in(select(StackTrash.stack_id)))).all()
    )
    stack_ids = [s.id for s in stacks]
    if not stack_ids:
        return []
    tiles = db.scalars(
        select(DetectionTile).where(
            DetectionTile.stack_id.in_(stack_ids),
            DetectionTile.complete == True,  # noqa: E712
        )
    ).all()
    return [_tile_dict(t) for t in tiles]


@router.get("/projects/{project_id}/cell-sets")
def list_cell_sets(
    project_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    _membership_project(db, project_id, user)
    rows = db.scalars(
        select(CellSet)
        .where(CellSet.project_id == project_id, CellSet.source_stack_id.is_(None) | CellSet.source_stack_id.not_in(select(StackTrash.stack_id)))
        .order_by(CellSet.created_at.desc())
    ).all()
    tile_rows = db.execute(
        select(
            DetectionTile.id,
            DetectionTile.col,
            DetectionTile.row,
            StackPlane.absolute_path,
            SourceStack.id,
            SourceStack.name,
        )
        .join(StackPlane, StackPlane.id == DetectionTile.plane_id)
        .join(SourceStack, SourceStack.id == DetectionTile.stack_id)
        .where(SourceStack.project_id == project_id)
    ).all()
    tiles = {
        tile_id: dict(
            source_file=path,
            tile_xy=[col, row],
            stack_id=stack_id,
            stack_name=stack_name,
        )
        for tile_id, col, row, path, stack_id, stack_name in tile_rows
    }
    stacks = {
        stack.id: stack.name
        for stack in db.scalars(
            select(SourceStack).where(SourceStack.project_id == project_id)
        ).all()
    }
    result = []
    for row in rows:
        info = tiles.get(row.source_tile_id or "")
        meta = json.loads(row.meta_json or "{}")
        mask_dir = Path(row.path) / "mask"
        has_mask = False
        if mask_dir.is_dir():
            has_mask = any(
                (mask_dir / f"{key}.png").is_file()
                for key in (meta.get("planes") or {})
            ) or any(mask_dir.glob("*.png"))
        result.append(
            {
                **_cell_dict(row),
                "source_file": (info or {}).get("source_file") or row.path,
                "tile_xy": (info or {}).get("tile_xy"),
                "stack_name": (info or {}).get("stack_name")
                or stacks.get(row.source_stack_id or ""),
                "has_mask": has_mask,
            }
        )
    return result


def _mask_area_px(cell: CellSet) -> int:
    meta = json.loads(cell.meta_json or "{}")
    folder = Path(cell.path)
    total = 0
    keys = list((meta.get("planes") or {}).keys()) or ["000"]
    current = meta.get("current_mask") or {}
    for key in keys:
        name = current.get(key) or f"{key}.png"
        path = folder / "mask" / Path(str(name)).name
        if not path.is_file():
            path = folder / "mask" / f"{key}.png"
        if not path.is_file():
            continue
        with Image.open(path) as mask:
            arr = np.asarray(mask.convert("L"))
        total += int((arr > 0).sum())
    return total


@router.get("/projects/{project_id}/coverage")
def project_coverage(
    project_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Separate whole-cell, fragment, and stained-area coverage. Not a cell count."""
    _membership_project(db, project_id, user)
    rows = db.scalars(select(CellSet).where(CellSet.project_id == project_id)).all()
    summary = {
        "whole_cell_count": 0,
        "fragment_count": 0,
        "whole_cell_mask_area_px": 0,
        "fragment_mask_area_px": 0,
        "graded_whole_cells": 0,
        "graded_fragments": 0,
    }
    for row in rows:
        meta = json.loads(row.meta_json or "{}")
        kind = normalize_object_class(meta.get("object_class"))
        area = _mask_area_px(row)
        rating = meta.get("quality_rating")
        if kind == "fragment":
            summary["fragment_count"] += 1
            summary["fragment_mask_area_px"] += area
            if rating is not None:
                summary["graded_fragments"] += 1
        else:
            summary["whole_cell_count"] += 1
            summary["whole_cell_mask_area_px"] += area
            if rating is not None:
                summary["graded_whole_cells"] += 1
    summary["total_mask_area_px"] = (
        summary["whole_cell_mask_area_px"] + summary["fragment_mask_area_px"]
    )
    return summary


class ImportCellSet(BaseModel):
    path: str
    label: str = ""


@router.post("/projects/{project_id}/cell-sets/import")
def import_cell_set(
    project_id: str,
    body: ImportCellSet,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    _membership_project(db, project_id, user)
    folder = resolve_under_permitted(body.path)
    ident = str(uuid.uuid4())
    if get_settings().storage.six_folder_layout:
        import shutil
        dest = get_settings().storage_path("cell-history") / ident / uuid.uuid4().hex
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(folder, dest)
        folder = dest
    try:
        meta = validate_imported_cell_folder(folder)
    except (OSError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    row = CellSet(
        id=ident,
        project_id=project_id,
        path=str(folder),
        source="import",
        complete=False,
        plane_count=len(meta.get("planes") or {}),
        crop_size=int(meta.get("crop_size") or 256),
        label=body.label or folder.name,
        meta_json=json.dumps(meta),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return _cell_dict(row)


@router.get("/cell-sets/{cell_id}")
def get_cell_set(
    cell_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    cell = db.get(CellSet, cell_id)
    if not cell:
        raise HTTPException(404)
    _membership_project(db, cell.project_id, user)
    meta = json.loads(cell.meta_json or "{}")
    masks = {
        key: mask_file(Path(cell.path), meta, key).is_file()
        for key in (meta.get("planes") or {})
    }
    stack = db.get(SourceStack, cell.source_stack_id) if cell.source_stack_id else None
    tile = db.get(DetectionTile, cell.source_tile_id) if cell.source_tile_id else None
    return {**_cell_dict(cell), "masks": masks, "meta": meta,
            "stack_name": stack.name if stack else None, "tile_xy": [tile.col,tile.row] if tile else None}


@router.get("/cell-sets/{cell_id}/image/{plane_key}")
def cell_image(
    cell_id: str,
    plane_key: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    cell = db.get(CellSet, cell_id)
    if not cell:
        raise HTTPException(404)
    _membership_project(db, cell.project_id, user)
    meta = json.loads(cell.meta_json or "{}")
    rel = (meta.get("planes") or {}).get(plane_key)
    if not rel:
        raise HTTPException(404, "Plane not found")
    path = Path(cell.path) / rel
    if not path.is_file():
        raise HTTPException(404)
    return Response(content=path.read_bytes(), media_type="image/png")


@router.get("/cell-sets/{cell_id}/mask/{plane_key}")
def cell_mask(
    cell_id: str,
    plane_key: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    cell = db.get(CellSet, cell_id)
    if not cell:
        raise HTTPException(404)
    _membership_project(db, cell.project_id, user)
    meta = json.loads(cell.meta_json or "{}")
    if plane_key not in meta.get("planes", {}):
        raise HTTPException(404)
    path = mask_file(Path(cell.path), meta, plane_key)
    if not path.is_file():
        raise HTTPException(404)
    data = path.read_bytes()
    return Response(content=data, media_type="image/png", headers={"X-Mask-Revision": hashlib.sha256(data).hexdigest()})


class MaskStroke(BaseModel):
    plane_key: str
    mode: Literal["draw", "erase", "clear", "restore"] = "draw"
    points: list[list[float]] = Field(default_factory=list)
    base_revision: str | None = None
    snapshot: str = ""
    brush: int = Field(default=8, ge=1, le=128)
    closed: bool = True


@router.post("/cell-sets/{cell_id}/mask")
def update_mask(
    cell_id: str,
    body: MaskStroke,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    cell = db.get(CellSet, cell_id)
    if not cell:
        raise HTTPException(404)
    _membership_project(db, cell.project_id, user)
    if cell.complete:
        raise HTTPException(409, "Cell is complete; reopen before editing masks")
    meta = json.loads(cell.meta_json or "{}")
    if body.plane_key not in (meta.get("planes") or {}):
        raise HTTPException(422, "Unknown plane key")
    size = int(meta.get("crop_size") or cell.crop_size)
    guard = db.execute(update(CellSet).where(CellSet.id == cell.id, CellSet.complete == False)
                       .values(updated_at=datetime.utcnow()))
    if not guard.rowcount:
        raise HTTPException(409, "Cell is complete")
    db.refresh(cell)
    meta = json.loads(cell.meta_json or "{}")
    mask_path = mask_file(Path(cell.path), meta, body.plane_key)
    previous = mask_path.read_bytes() if mask_path.is_file() else b""
    revision = hashlib.sha256(previous).hexdigest() if previous else "empty"
    if body.base_revision is not None and body.base_revision != revision:
        raise HTTPException(409, "Mask changed. Reload before editing.")
    if body.mode == "restore":
        try:
            data = base64.b64decode(body.snapshot, validate=True)
            if data:
                with Image.open(io.BytesIO(data)) as saved:
                    if saved.format != "PNG" or saved.size != (size, size) or saved.mode != "L":
                        raise ValueError
                    saved.load()
        except (ValueError, OSError) as exc:
            raise HTTPException(422, "Invalid mask snapshot") from exc
    elif body.mode == "clear":
        data = b""
    else:
        if len(body.points) < 2 or any(len(pt) != 2 for pt in body.points):
            raise HTTPException(422, "A stroke needs at least two points")
        if previous:
            with Image.open(io.BytesIO(previous)) as existing:
                mask = existing.convert("L")
        else:
            mask = Image.new("L", (size, size), 0)
        draw = ImageDraw.Draw(mask)
        pts = [(float(p[0]), float(p[1])) for p in body.points]
        fill = 0 if body.mode == "erase" else 255
        if body.closed and len(pts) >= 3:
            draw.polygon(pts, outline=fill, fill=fill)
        else:
            width = body.brush
            draw.line(pts, fill=fill, width=width, joint="curve")
            r = max(1, width // 2)
            for x, y in pts:
                draw.ellipse((x - r, y - r, x + r, y + r), fill=fill)
        buffer = io.BytesIO()
        mask.save(buffer, format="PNG")
        data = buffer.getvalue()
    if data == previous:
        db.rollback()
        return dict(ok=True, plane_key=body.plane_key, previous=base64.b64encode(previous).decode("ascii"),
                    revision=revision)
    fork_cell_folder(cell)
    mask_path = Path(cell.path) / "mask" / f"{body.plane_key}.png"
    if get_settings().storage.six_folder_layout:
        store_mask(Path(cell.path), meta, body.plane_key, data)
        cell.meta_json = json.dumps(meta)
    elif data:
        mask_path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=mask_path.parent, delete=False) as tmp:
            tmp.write(data)
        os.replace(tmp.name, mask_path)
    else:
        mask_path.unlink(missing_ok=True)
    cell.updated_at = datetime.utcnow()
    db.commit()
    return dict(ok=True, plane_key=body.plane_key, previous=base64.b64encode(previous).decode("ascii"),
                revision=hashlib.sha256(data).hexdigest() if data else "empty")


@router.post("/cell-sets/{cell_id}/complete")
def complete_cell(
    cell_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    cell = db.get(CellSet, cell_id)
    if not cell:
        raise HTTPException(404)
    _membership_project(db, cell.project_id, user)
    meta = json.loads(cell.meta_json or "{}")
    db.execute(update(CellSet).where(CellSet.id == cell.id).values(updated_at=datetime.utcnow()))
    center_mask = mask_file(Path(cell.path), meta, "000")
    if not center_mask.is_file():
        # Fall back to first plane key if import used nonstandard naming already normalized.
        planes = list((meta.get("planes") or {}).keys())
        if not planes:
            raise HTTPException(422, "No planes in cell folder")
        center_mask = mask_file(Path(cell.path), meta, planes[0])
    if not center_mask.is_file():
        raise HTTPException(422, "Draw a mask on the center plane before completing")
    with Image.open(center_mask) as img:
        if not any(img.getdata()):
            raise HTTPException(422, "Center mask is empty")
    fork_cell_folder(cell)
    (Path(cell.path) / "complete.json").write_text(
        json.dumps({"complete": True, "at": datetime.utcnow().isoformat()}),
        encoding="utf-8",
    )
    cell.complete = True
    cell.updated_at = datetime.utcnow()
    db.commit()
    return _cell_dict(cell)


@router.post("/cell-sets/{cell_id}/reopen")
def reopen_cell(
    cell_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    cell = db.get(CellSet, cell_id)
    if not cell:
        raise HTTPException(404)
    _membership_project(db, cell.project_id, user)
    cell.complete = False
    cell.updated_at = datetime.utcnow()
    fork_cell_folder(cell)
    complete_marker = Path(cell.path) / "complete.json"
    if complete_marker.is_file():
        complete_marker.unlink()
    db.commit()
    return _cell_dict(cell)


class QualityRatingIn(BaseModel):
    rating: int = Field(ge=0, le=5)


@router.post("/cell-sets/{cell_id}/quality")
def set_cell_quality(
    cell_id: str,
    body: QualityRatingIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Store a 0Ã¢â‚¬â€œ5 mask quality rating (for later filtering / training use)."""
    cell = db.get(CellSet, cell_id)
    if not cell:
        raise HTTPException(404)
    _membership_project(db, cell.project_id, user)
    meta = json.loads(cell.meta_json or "{}")
    meta["quality_rating"] = int(body.rating)
    cell.meta_json = json.dumps(meta)
    cell.updated_at = datetime.utcnow()
    fork_cell_folder(cell)
    folder_meta = Path(cell.path) / "meta.json"
    if folder_meta.is_file():
        try:
            on_disk = json.loads(folder_meta.read_text(encoding="utf-8"))
        except Exception:
            on_disk = {}
        on_disk["quality_rating"] = int(body.rating)
        folder_meta.write_text(json.dumps(on_disk, indent=2), encoding="utf-8")
    db.commit()
    return _cell_dict(cell)


class TrainDetectorIn(BaseModel):
    tile_ids: list[str] = Field(min_length=1)
    val_fraction: float = Field(default=0.2, ge=0, lt=1)
    config: dict[str, Any] = Field(default_factory=dict)


class TrainSegmenterIn(BaseModel):
    cell_ids: list[str] = Field(min_length=1)
    val_fraction: float = Field(default=0.2, ge=0, lt=1)
    config: dict[str, Any] = Field(default_factory=dict)


@router.post("/projects/{project_id}/jobs/train-detector")
def train_detector(
    project_id: str,
    body: TrainDetectorIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    _membership_project(db, project_id, user)
    try:
        dataset = build_detector_dataset(
            db, project_id, body.tile_ids, val_fraction=body.val_fraction
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    settings = get_settings()
    worker = Path(__file__).resolve().parents[1] / "workers" / "cascade_worker.py"
    config = dict(
        action="train_detector",
        dataset=str(dataset),
        astroseg_path=str(settings.astroseg.package_path),
        config=body.config,
        require_cuda=True,
    )
    job = create_and_submit_job(
        db,
        project_id=project_id,
        kind="train",
        config=config,
        user_id=user.id,
        command=["python", str(worker), "--job-dir", "."],
    )
    return dict(
        id=job.id,
        status=job.status,
        dataset=str(dataset),
        split_basis=json.loads(dataset.read_text(encoding="utf-8"))["split_basis"],
    )


@router.post("/projects/{project_id}/jobs/train-segmenter")
def train_segmenter(
    project_id: str,
    body: TrainSegmenterIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    _membership_project(db, project_id, user)
    try:
        dataset, depth = build_segmenter_dataset(
            db, project_id, body.cell_ids, val_fraction=body.val_fraction
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    settings = get_settings()
    worker = Path(__file__).resolve().parents[1] / "workers" / "cascade_worker.py"
    train_cfg = {"depth": depth, **body.config}
    config = dict(
        action="train_segmenter",
        dataset=str(dataset),
        astroseg_path=str(settings.astroseg.package_path),
        config=train_cfg,
        require_cuda=True,
    )
    job = create_and_submit_job(
        db,
        project_id=project_id,
        kind="train",
        config=config,
        user_id=user.id,
        command=["python", str(worker), "--job-dir", "."],
    )
    return dict(
        id=job.id,
        status=job.status,
        dataset=str(dataset),
        depth=depth,
        split_basis=json.loads(dataset.read_text(encoding="utf-8"))["split_basis"],
    )
