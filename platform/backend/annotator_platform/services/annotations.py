from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Any

import numpy as np
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from annotator_platform.db.models import (
    AnnotationOp,
    Cell,
    CellPlaneMask,
    CoverageRegion,
    StackRevision,
)
from annotator_platform.services.colors import color_for_stable_id
from annotator_platform.services.masks import (
    bbox_from_points,
    branch_trace_mask,
    brush_stroke_mask,
    closed_loop_mask,
    load_mask_png,
    mask_storage_path,
    save_mask_png,
)


def get_revision(db: Session, stack_id: str) -> int:
    row = db.get(StackRevision, stack_id)
    if row is None:
        row = StackRevision(stack_id=stack_id, revision=0)
        db.add(row)
        db.flush()
    return row.revision


def bump_revision(db: Session, stack_id: str) -> int:
    row = db.get(StackRevision, stack_id)
    if row is None:
        row = StackRevision(stack_id=stack_id, revision=0)
        db.add(row)
    row.revision += 1
    db.flush()
    return row.revision


def _apply_operation(
    db: Session,
    *,
    stack_id: str,
    user_id: str,
    client_op_id: str,
    base_revision: int,
    op_type: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Apply a versioned annotation op with optimistic concurrency."""
    # Idempotent replay
    existing = db.scalar(
        select(AnnotationOp).where(
            AnnotationOp.stack_id == stack_id,
            AnnotationOp.client_op_id == client_op_id,
        )
    )
    if existing is not None:
        return {
            "status": existing.status,
            "result_revision": existing.result_revision,
            "op_id": existing.id,
            "replayed": True,
        }

    from annotator_platform.db.models import StackPlane

    plane_ids = []
    for key in ("plane_id", "from_plane_id", "to_plane_id"):
        if payload.get(key):
            plane_ids.append(payload[key])
    plane_ids.extend(payload.get("plane_ids", []))
    plane_ids.extend(payload.get("between_plane_ids", []))
    for pid in plane_ids:
        plane = db.get(StackPlane, pid)
        if not plane or plane.stack_id != stack_id:
            raise HTTPException(422, "Plane does not belong to this stack")
    current = get_revision(db, stack_id)
    conflict = False
    if base_revision < current and _may_conflict(
        db, stack_id, op_type, payload, base_revision
    ):
        conflict = True
        op = AnnotationOp(
            stack_id=stack_id,
            user_id=user_id,
            client_op_id=client_op_id,
            base_revision=base_revision,
            result_revision=current,
            op_type=op_type,
            payload_json=json.dumps(payload),
            status="conflict",
        )
        db.add(op)
        db.commit()
        return {
            "status": "conflict",
            "result_revision": current,
            "op_id": op.id,
            "conflict": _conflict_payload(db, stack_id, payload),
        }

    from .recovery import capture, touched

    payload = {k: v for k, v in payload.items() if not k.startswith("_")}
    identities = touched(db, stack_id, op_type, payload)
    before = capture(db, stack_id, identities)
    result = _dispatch(db, stack_id, op_type, payload)
    new_ids = set(identities)
    for key in ("cell_id", "target_cell_id", "new_cell_id"):
        if result.get(key):
            new_ids.add(result[key])
    new_ids.update(result.get("created", []))
    if result.get("coverage_id"):
        new_ids.add("coverage:" + result["coverage_id"])
    if new_ids:
        for identity in new_ids:
            before.setdefault(identity, None)
        payload.update(
            _before_state=before, _after_state=capture(db, stack_id, new_ids)
        )
    rev = bump_revision(db, stack_id)
    op = AnnotationOp(
        stack_id=stack_id,
        user_id=user_id,
        client_op_id=client_op_id,
        base_revision=base_revision,
        result_revision=rev,
        op_type=op_type,
        payload_json=json.dumps(payload),
        status="applied",
    )
    db.add(op)
    db.commit()
    return {
        "status": "applied",
        "result_revision": rev,
        "op_id": op.id,
        "result": result,
        "conflict": conflict,
    }


def _may_conflict(
    db: Session,
    stack_id: str,
    op_type: str,
    payload: dict[str, Any],
    base_revision: int,
) -> bool:
    """Conflict if overlapping cells/geometry changed since base_revision."""
    from .recovery import touched

    cell_ids = touched(db, stack_id, op_type, payload)
    if not cell_ids and op_type in {"draw_new", "coverage"}:
        # Independent new cells / coverage can merge unless same region heavily edited —
        # for coverage, check overlapping boxes via later ops.
        recent = db.scalars(
            select(AnnotationOp).where(
                AnnotationOp.stack_id == stack_id,
                AnnotationOp.result_revision > base_revision,
                AnnotationOp.status == "applied",
            )
        ).all()
        if op_type == "draw_new":
            return False
        for op in recent:
            if op.op_type == "coverage":
                other = json.loads(op.payload_json)
                if (
                    payload.get("plane_id") is not None
                    and other.get("plane_id") is not None
                    and payload["plane_id"] != other["plane_id"]
                ):
                    continue
                if (
                    payload["x"] < other["x"] + other["width"]
                    and other["x"] < payload["x"] + payload["width"]
                    and payload["y"] < other["y"] + other["height"]
                    and other["y"] < payload["y"] + payload["height"]
                ):
                    return True
        return False

    recent = db.scalars(
        select(AnnotationOp).where(
            AnnotationOp.stack_id == stack_id,
            AnnotationOp.result_revision > base_revision,
            AnnotationOp.status == "applied",
        )
    ).all()
    for op in recent:
        other = json.loads(op.payload_json)
        other_ids = touched(db, stack_id, op.op_type, other) | set(
            other.get("_after_state", {})
        )
        if cell_ids & other_ids:
            return True
    return False


def _conflict_payload(
    db: Session, stack_id: str, payload: dict[str, Any]
) -> dict[str, Any]:
    cell_id = payload.get("cell_id")
    cell = db.get(Cell, cell_id) if cell_id else None
    return {
        "message": "Conflicting edit on shared annotation objects",
        "current_cell": None
        if cell is None
        else {
            "id": cell.id,
            "stable_id": cell.stable_id,
            "grade": cell.grade,
            "revision": cell.revision,
            "deleted": cell.deleted,
        },
    }


def _dispatch(
    db: Session, stack_id: str, op_type: str, payload: dict[str, Any]
) -> dict[str, Any]:
    handlers = {
        "draw_new": _op_draw_new,
        "add_to_cell": _op_add_to_cell,
        "erase": _op_erase,
        "grade": _op_grade,
        "link": _op_link,
        "unlink": _op_unlink,
        "merge": _op_merge,
        "split": _op_split,
        "delete": _op_delete,
        "branch_trace": _op_branch_trace,
        "soma": _op_soma,
        "coverage": _op_coverage,
        "interpolate_fill": _op_interpolate_fill,
        "set_soma_status": _op_set_soma_status,
        "set_notes": _op_set_notes,
    }
    if op_type not in handlers:
        raise HTTPException(status_code=400, detail=f"Unknown op_type: {op_type}")
    return handlers[op_type](db, stack_id, payload)


def _points(payload: dict[str, Any]) -> list[tuple[float, float]]:
    return [(float(p[0]), float(p[1])) for p in payload["points"]]


def _stroke_mask(payload: dict[str, Any]) -> tuple[np.ndarray, int, int, int, int]:
    points = _points(payload)
    radius = payload.get("radius")
    pad = int(max(1, float(radius) + 1)) if radius is not None else 1
    x, y, w, h = bbox_from_points(points, pad=pad)
    if radius is None:
        return closed_loop_mask(points, x, y, w, h), x, y, w, h
    return brush_stroke_mask(points, float(radius), x, y, w, h), x, y, w, h


def _op_draw_new(db: Session, stack_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    plane_id = payload["plane_id"]
    mask, x, y, w, h = _stroke_mask(payload)
    stable_id = payload.get("stable_id") or f"cell-{uuid.uuid4().hex[:10]}"
    cell = Cell(
        stack_id=stack_id,
        stable_id=stable_id,
        grade=int(payload.get("grade", 0)),
        color=color_for_stable_id(stable_id),
        origin="human",
    )
    db.add(cell)
    db.flush()
    path = mask_storage_path(stack_id, cell.id, plane_id)
    save_mask_png(mask, path)
    pm = CellPlaneMask(
        cell_id=cell.id,
        plane_id=plane_id,
        x=x,
        y=y,
        width=w,
        height=h,
        mask_path=str(path),
        provenance="manual",
    )
    db.add(pm)
    db.flush()
    return {"cell_id": cell.id, "stable_id": stable_id, "plane_mask_id": pm.id}


def _op_add_to_cell(
    db: Session, stack_id: str, payload: dict[str, Any]
) -> dict[str, Any]:
    cell = _require_cell(db, stack_id, payload["cell_id"])
    plane_id = payload["plane_id"]
    new_mask, x, y, w, h = _stroke_mask(payload)
    existing = db.scalar(
        select(CellPlaneMask).where(
            CellPlaneMask.cell_id == cell.id, CellPlaneMask.plane_id == plane_id
        )
    )
    if existing:
        old = load_mask_png(Path_wait(existing.mask_path))
        # Merge into expanded bbox
        nx0 = min(existing.x, x)
        ny0 = min(existing.y, y)
        nx1 = max(existing.x + existing.width, x + w)
        ny1 = max(existing.y + existing.height, y + h)
        nw, nh = nx1 - nx0, ny1 - ny0
        combined = np.zeros((nh, nw), dtype=bool)
        combined[
            existing.y - ny0 : existing.y - ny0 + existing.height,
            existing.x - nx0 : existing.x - nx0 + existing.width,
        ] = old
        combined[y - ny0 : y - ny0 + h, x - nx0 : x - nx0 + w] |= new_mask
        existing.mask_path = _save_version(combined, existing.mask_path)
        _reframe_soma(existing, nx0, ny0, nw, nh)
        existing.x, existing.y, existing.width, existing.height = nx0, ny0, nw, nh
        existing.revision += 1
        existing.provenance = "manual"
        cell.revision += 1
        cell.updated_at = datetime.utcnow()
        db.flush()
        return {"cell_id": cell.id, "plane_mask_id": existing.id, "merged": True}

    path = mask_storage_path(stack_id, cell.id, plane_id)
    save_mask_png(new_mask, path)
    pm = CellPlaneMask(
        cell_id=cell.id,
        plane_id=plane_id,
        x=x,
        y=y,
        width=w,
        height=h,
        mask_path=str(path),
        provenance="manual",
    )
    db.add(pm)
    cell.revision += 1
    cell.updated_at = datetime.utcnow()
    db.flush()
    return {"cell_id": cell.id, "plane_mask_id": pm.id, "merged": False}


def Path_wait(p: str):
    from pathlib import Path

    return Path(p)


def _op_erase(db: Session, stack_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    plane_id = payload["plane_id"]
    erase, x, y, w, h = _stroke_mask(payload)
    cell_ids = payload.get("cell_ids") or []
    q = select(CellPlaneMask).where(CellPlaneMask.plane_id == plane_id)
    if cell_ids:
        q = q.where(CellPlaneMask.cell_id.in_(cell_ids))
    changed = []
    for pm in db.scalars(q).all():
        cell = db.get(Cell, pm.cell_id)
        if cell is None or cell.stack_id != stack_id or cell.deleted:
            continue
        # Overlap test
        if (
            pm.x + pm.width <= x
            or x + w <= pm.x
            or pm.y + pm.height <= y
            or y + h <= pm.y
        ):
            continue
        mask = load_mask_png(Path_wait(pm.mask_path))
        # Align erase into pm coords
        ox0 = max(pm.x, x)
        oy0 = max(pm.y, y)
        ox1 = min(pm.x + pm.width, x + w)
        oy1 = min(pm.y + pm.height, y + h)
        local = erase[oy0 - y : oy1 - y, ox0 - x : ox1 - x]
        mask[oy0 - pm.y : oy1 - pm.y, ox0 - pm.x : ox1 - pm.x] &= ~local
        if not mask.any():
            db.delete(pm)
            changed.append({"cell_id": cell.id, "removed_plane": True})
        else:
            pm.mask_path = _save_version(mask, pm.mask_path)
            if pm.soma_path:
                pm.soma_path = _save_version(
                    load_mask_png(Path_wait(pm.soma_path)) & mask, pm.soma_path
                )
            pm.revision += 1
            changed.append({"cell_id": cell.id, "removed_plane": False})
        cell.revision += 1
        cell.updated_at = datetime.utcnow()
    db.flush()
    return {"changed": changed}


def _op_grade(db: Session, stack_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    cell = _require_cell(db, stack_id, payload["cell_id"])
    grade = int(payload["grade"])
    if grade < 0 or grade > 5:
        raise HTTPException(status_code=400, detail="grade must be 0-5")
    cell.grade = grade
    cell.revision += 1
    cell.updated_at = datetime.utcnow()
    db.flush()
    return {"cell_id": cell.id, "grade": grade}


def _op_link(db: Session, stack_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Link previously independent cells into the target stable identity."""
    target = _require_cell(db, stack_id, payload["target_cell_id"])
    source_ids = payload["source_cell_ids"]
    moved = []
    for sid in source_ids:
        src = _require_cell(db, stack_id, sid)
        if src.id == target.id:
            continue
        if src.grade and target.grade and src.grade != target.grade:
            if "grade_choice" not in payload:
                raise HTTPException(
                    status_code=409,
                    detail="Merged cells have different grades; provide grade_choice",
                )
            chosen = int(payload["grade_choice"])
            if not 0 <= chosen <= 5:
                raise HTTPException(422, "Grade must be 0–5")
            target.grade = chosen
        for pm in db.scalars(
            select(CellPlaneMask).where(CellPlaneMask.cell_id == src.id)
        ).all():
            existing = db.scalar(
                select(CellPlaneMask).where(
                    CellPlaneMask.cell_id == target.id,
                    CellPlaneMask.plane_id == pm.plane_id,
                )
            )
            if existing is None:
                pm.cell_id = target.id
            else:
                # OR-merge masks
                _or_merge_plane_masks(existing, pm)
                db.delete(pm)
        src.deleted = True
        src.revision += 1
        from annotator_platform.db.cascade import CascadeItem
        for item in db.scalars(select(CascadeItem).where(CascadeItem.stack_id==stack_id)):
            linked=json.loads(item.payload)
            if linked.get('cell_id')==src.id:
                linked['cell_id']=target.id
                if item.kind=='review':
                    linked['deleted']=True  # merged shape needs a fresh completeness review
                item.payload=json.dumps(linked);item.version+=1
        moved.append(src.id)
    target.revision += 1
    target.updated_at = datetime.utcnow()
    db.flush()
    return {"target_cell_id": target.id, "merged_from": moved}


def _or_merge_plane_masks(dst: CellPlaneMask, src: CellPlaneMask) -> None:
    a = load_mask_png(Path_wait(dst.mask_path))
    b = load_mask_png(Path_wait(src.mask_path))
    nx0 = min(dst.x, src.x)
    ny0 = min(dst.y, src.y)
    nx1 = max(dst.x + dst.width, src.x + src.width)
    ny1 = max(dst.y + dst.height, src.y + src.height)
    nw, nh = nx1 - nx0, ny1 - ny0
    combined = np.zeros((nh, nw), dtype=bool)
    combined[
        dst.y - ny0 : dst.y - ny0 + dst.height, dst.x - nx0 : dst.x - nx0 + dst.width
    ] = a
    combined[
        src.y - ny0 : src.y - ny0 + src.height, src.x - nx0 : src.x - nx0 + src.width
    ] |= b
    dst.mask_path = _save_version(combined, dst.mask_path)
    _reframe_soma(dst, nx0, ny0, nw, nh)
    if src.soma_path:
        other = load_mask_png(Path_wait(src.soma_path))
        soma = (
            load_mask_png(Path_wait(dst.soma_path))
            if dst.soma_path
            else np.zeros((nh, nw), bool)
        )
        soma[
            src.y - ny0 : src.y - ny0 + src.height,
            src.x - nx0 : src.x - nx0 + src.width,
        ] |= other
        dst.soma_path = _save_version(soma, dst.mask_path)
    dst.x, dst.y, dst.width, dst.height = nx0, ny0, nw, nh
    dst.revision += 1


def _op_unlink(db: Session, stack_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Detach selected plane masks into a new cell identity without deleting geometry."""
    cell = _require_cell(db, stack_id, payload["cell_id"])
    plane_ids = set(payload["plane_ids"])
    new_stable = payload.get("stable_id") or f"cell-{uuid.uuid4().hex[:10]}"
    new_cell = Cell(
        stack_id=stack_id,
        stable_id=new_stable,
        grade=cell.grade,
        color=color_for_stable_id(new_stable),
        origin="human",
        soma_status=cell.soma_status,
    )
    db.add(new_cell)
    db.flush()
    moved = []
    for pm in db.scalars(
        select(CellPlaneMask).where(CellPlaneMask.cell_id == cell.id)
    ).all():
        if pm.plane_id in plane_ids:
            pm.cell_id = new_cell.id
            moved.append(pm.id)
    cell.revision += 1
    db.flush()
    return {"new_cell_id": new_cell.id, "moved_masks": moved}


def _op_merge(db: Session, stack_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    payload = {
        **payload,
        "target_cell_id": payload["cell_ids"][0],
        "source_cell_ids": payload["cell_ids"][1:],
    }
    return _op_link(db, stack_id, payload)


def _op_split(db: Session, stack_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Split scope: current-plane geometry vs full 3D identity."""
    scope = payload.get("scope", "plane")
    if scope == "identity":
        return _op_unlink(db, stack_id, payload)
    # plane scope: split connected components on one plane into new identities
    cell = _require_cell(db, stack_id, payload["cell_id"])
    plane_id = payload["plane_id"]
    pm = db.scalar(
        select(CellPlaneMask).where(
            CellPlaneMask.cell_id == cell.id, CellPlaneMask.plane_id == plane_id
        )
    )
    if pm is None:
        raise HTTPException(status_code=404, detail="No mask on plane")
    from skimage.measure import label as sk_label

    mask = load_mask_png(Path_wait(pm.mask_path))
    labeled = sk_label(mask, connectivity=2)
    n = int(labeled.max())
    if n <= 1:
        return {"cell_id": cell.id, "parts": 1}
    # Keep component 1 on original; spawn new cells for others
    created = []
    for comp in range(2, n + 1):
        part = labeled == comp
        ys, xs = np.where(part)
        if len(xs) == 0:
            continue
        # Local crop
        y0, y1 = int(ys.min()), int(ys.max()) + 1
        x0, x1 = int(xs.min()), int(xs.max()) + 1
        crop = part[y0:y1, x0:x1]
        stable = f"cell-{uuid.uuid4().hex[:10]}"
        new_cell = Cell(
            stack_id=stack_id,
            stable_id=stable,
            grade=cell.grade,
            color=color_for_stable_id(stable),
        )
        db.add(new_cell)
        db.flush()
        path = mask_storage_path(stack_id, new_cell.id, plane_id)
        save_mask_png(crop, path)
        db.add(
            CellPlaneMask(
                cell_id=new_cell.id,
                plane_id=plane_id,
                x=pm.x + x0,
                y=pm.y + y0,
                width=x1 - x0,
                height=y1 - y0,
                mask_path=str(path),
            )
        )
        created.append(new_cell.id)
        mask[part] = False
    pm.mask_path = _save_version(mask, pm.mask_path)
    pm.revision += 1
    cell.revision += 1
    db.flush()
    return {"cell_id": cell.id, "created": created}


def _op_delete(db: Session, stack_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    cell = _require_cell(db, stack_id, payload["cell_id"])
    cell.deleted = True
    cell.revision += 1
    cell.updated_at = datetime.utcnow()
    db.flush()
    return {"cell_id": cell.id, "deleted": True}


def _op_branch_trace(
    db: Session, stack_id: str, payload: dict[str, Any]
) -> dict[str, Any]:
    cell = _require_cell(db, stack_id, payload["cell_id"])
    plane_id = payload["plane_id"]
    centerline = [(float(p[0]), float(p[1])) for p in payload["centerline"]]
    radii = [float(r) for r in payload["radii"]]
    x, y, w, h = bbox_from_points(centerline, pad=int(max(radii)) + 2)
    mask = branch_trace_mask(centerline, radii, x, y, w, h)
    # Store editable trace sidecar
    trace_meta = mask_storage_path(
        stack_id, cell.id, plane_id, kind="trace"
    ).with_suffix(".json")
    trace_meta.parent.mkdir(parents=True, exist_ok=True)
    trace_meta.write_text(
        json.dumps({"centerline": centerline, "radii": radii}), encoding="utf-8"
    )
    existing = db.scalar(
        select(CellPlaneMask).where(
            CellPlaneMask.cell_id == cell.id, CellPlaneMask.plane_id == plane_id
        )
    )
    if existing:
        # OR into existing
        old = load_mask_png(Path_wait(existing.mask_path))
        nx0 = min(existing.x, x)
        ny0 = min(existing.y, y)
        nx1 = max(existing.x + existing.width, x + w)
        ny1 = max(existing.y + existing.height, y + h)
        nw, nh = nx1 - nx0, ny1 - ny0
        combined = np.zeros((nh, nw), dtype=bool)
        combined[
            existing.y - ny0 : existing.y - ny0 + existing.height,
            existing.x - nx0 : existing.x - nx0 + existing.width,
        ] = old
        combined[y - ny0 : y - ny0 + h, x - nx0 : x - nx0 + w] |= mask
        existing.mask_path = _save_version(combined, existing.mask_path)
        _reframe_soma(existing, nx0, ny0, nw, nh)
        existing.x, existing.y, existing.width, existing.height = nx0, ny0, nw, nh
        existing.revision += 1
        pm_id = existing.id
    else:
        path = mask_storage_path(stack_id, cell.id, plane_id)
        save_mask_png(mask, path)
        pm = CellPlaneMask(
            cell_id=cell.id,
            plane_id=plane_id,
            x=x,
            y=y,
            width=w,
            height=h,
            mask_path=str(path),
            provenance="branch_trace",
        )
        db.add(pm)
        db.flush()
        pm_id = pm.id
    cell.revision += 1
    db.flush()
    return {"cell_id": cell.id, "plane_mask_id": pm_id, "trace_path": str(trace_meta)}


def _op_soma(db: Session, stack_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    cell = _require_cell(db, stack_id, payload["cell_id"])
    plane_id = payload["plane_id"]
    points = _points(payload)
    pm = db.scalar(
        select(CellPlaneMask).where(
            CellPlaneMask.cell_id == cell.id, CellPlaneMask.plane_id == plane_id
        )
    )
    if pm is None:
        raise HTTPException(
            status_code=400, detail="Soma requires an existing cell mask on plane"
        )
    x, y, w, h = bbox_from_points(points)
    soma = closed_loop_mask(points, pm.x, pm.y, pm.width, pm.height)
    cell_mask = load_mask_png(Path_wait(pm.mask_path))
    soma &= cell_mask  # contained within cell
    path = mask_storage_path(stack_id, cell.id, plane_id, kind="soma")
    save_mask_png(soma, path)
    pm.soma_path = str(path)
    cell.soma_status = "known_present"
    cell.revision += 1
    db.flush()
    return {"cell_id": cell.id, "soma_path": str(path)}


def _op_set_soma_status(
    db: Session, stack_id: str, payload: dict[str, Any]
) -> dict[str, Any]:
    cell = _require_cell(db, stack_id, payload["cell_id"])
    status = payload["soma_status"]
    if status not in {"known_present", "known_absent", "unknown"}:
        raise HTTPException(status_code=400, detail="Invalid soma_status")
    cell.soma_status = status
    cell.revision += 1
    db.flush()
    return {"cell_id": cell.id, "soma_status": status}


def _op_set_notes(
    db: Session, stack_id: str, payload: dict[str, Any]
) -> dict[str, Any]:
    cell = _require_cell(db, stack_id, payload["cell_id"])
    cell.notes = str(payload.get("notes", ""))
    cell.truncated = bool(payload.get("truncated", cell.truncated))
    cell.revision += 1
    db.flush()
    return {"cell_id": cell.id}


def _op_coverage(db: Session, stack_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    kind = payload["kind"]
    if kind not in {"fully_annotated", "background", "uncertain"}:
        raise HTTPException(status_code=400, detail="Invalid coverage kind")
    region = CoverageRegion(
        stack_id=stack_id,
        plane_id=payload.get("plane_id"),
        kind=kind,
        x=float(payload["x"]),
        y=float(payload["y"]),
        width=float(payload["width"]),
        height=float(payload["height"]),
    )
    db.add(region)
    db.flush()
    return {"coverage_id": region.id}


def _op_interpolate_fill(
    db: Session, stack_id: str, payload: dict[str, Any]
) -> dict[str, Any]:
    """Linear morph between two anchor plane masks; never overwrite manual anchors."""
    cell = _require_cell(db, stack_id, payload["cell_id"])
    from_plane = payload["from_plane_id"]
    to_plane = payload["to_plane_id"]
    between = payload["between_plane_ids"]
    a = db.scalar(
        select(CellPlaneMask).where(
            CellPlaneMask.cell_id == cell.id, CellPlaneMask.plane_id == from_plane
        )
    )
    b = db.scalar(
        select(CellPlaneMask).where(
            CellPlaneMask.cell_id == cell.id, CellPlaneMask.plane_id == to_plane
        )
    )
    if a is None or b is None:
        raise HTTPException(status_code=400, detail="Both anchors required")
    ma = load_mask_png(Path_wait(a.mask_path))
    mb = load_mask_png(Path_wait(b.mask_path))
    # Align to common bbox
    nx0 = min(a.x, b.x)
    ny0 = min(a.y, b.y)
    nx1 = max(a.x + a.width, b.x + b.width)
    ny1 = max(a.y + a.height, b.y + b.height)
    nw, nh = nx1 - nx0, ny1 - ny0
    A = np.zeros((nh, nw), dtype=np.float32)
    B = np.zeros((nh, nw), dtype=np.float32)
    A[a.y - ny0 : a.y - ny0 + a.height, a.x - nx0 : a.x - nx0 + a.width] = ma
    B[b.y - ny0 : b.y - ny0 + b.height, b.x - nx0 : b.x - nx0 + b.width] = mb
    created = []
    n = len(between) + 1
    for i, pid in enumerate(between, start=1):
        existing = db.scalar(
            select(CellPlaneMask).where(
                CellPlaneMask.cell_id == cell.id, CellPlaneMask.plane_id == pid
            )
        )
        if (
            existing
            and existing.provenance == "manual"
            and not payload.get("overwrite_manual")
        ):
            continue
        t = i / n
        blend = (A * (1 - t) + B * t) >= 0.5
        path = mask_storage_path(stack_id, cell.id, pid)
        save_mask_png(blend, path)
        if existing:
            _reframe_soma(existing, nx0, ny0, nw, nh)
            existing.x, existing.y, existing.width, existing.height = nx0, ny0, nw, nh
            existing.mask_path = str(path)
            existing.provenance = "interpolated"
            existing.revision += 1
            created.append(existing.id)
        else:
            pm = CellPlaneMask(
                cell_id=cell.id,
                plane_id=pid,
                x=nx0,
                y=ny0,
                width=nw,
                height=nh,
                mask_path=str(path),
                provenance="interpolated",
            )
            db.add(pm)
            db.flush()
            created.append(pm.id)
    if cell.origin == "human":
        pass  # keep human origin; plane provenance tracks interpolated
    cell.revision += 1
    db.flush()
    return {"cell_id": cell.id, "filled": created}


def _require_cell(db: Session, stack_id: str, cell_id: str) -> Cell:
    cell = db.get(Cell, cell_id)
    if cell is None or cell.stack_id != stack_id or cell.deleted:
        raise HTTPException(status_code=404, detail="Cell not found")
    return cell


def list_cells_in_viewport(
    db: Session,
    stack_id: str,
    plane_id: str,
    x: float,
    y: float,
    width: float,
    height: float,
) -> list[dict[str, Any]]:
    rows = db.execute(
        select(Cell, CellPlaneMask)
        .join(CellPlaneMask, CellPlaneMask.cell_id == Cell.id)
        .where(
            Cell.stack_id == stack_id,
            Cell.deleted.is_(False),
            CellPlaneMask.plane_id == plane_id,
            CellPlaneMask.x + CellPlaneMask.width >= x,
            CellPlaneMask.x <= x + width,
            CellPlaneMask.y + CellPlaneMask.height >= y,
            CellPlaneMask.y <= y + height,
        )
        .order_by(Cell.id)
    )
    out = []
    for cell, pm in rows:
        out.append(
            {
                "id": cell.id,
                "stable_id": cell.stable_id,
                "grade": cell.grade,
                "color": cell.color,
                "soma_status": cell.soma_status,
                "truncated": cell.truncated,
                "origin": cell.origin,
                "review_status": cell.review_status,
                "notes": cell.notes,
                "revision": cell.revision,
                "mask": {
                    "x": pm.x,
                    "y": pm.y,
                    "width": pm.width,
                    "height": pm.height,
                    "mask_path": pm.mask_path,
                    "soma_path": pm.soma_path,
                    "provenance": pm.provenance,
                    "revision": pm.revision,
                },
            }
        )
    return out


def apply_operation(db, *, stack_id, **kwargs):
    from .locking import stack_lock

    with stack_lock(stack_id):
        db.expire_all()
        return _apply_operation(db, stack_id=stack_id, **kwargs)


def _save_version(mask, previous):
    from pathlib import Path

    path = Path(previous).with_name(uuid.uuid4().hex + ".png")
    save_mask_png(mask, path)
    return str(path)


def _reframe_soma(pm, x, y, width, height):
    if not pm.soma_path:
        return
    old = load_mask_png(Path_wait(pm.soma_path))
    result = np.zeros((height, width), bool)
    left, top = max(x, pm.x), max(y, pm.y)
    right, bottom = min(x + width, pm.x + pm.width), min(y + height, pm.y + pm.height)
    if right > left and bottom > top:
        result[top - y : bottom - y, left - x : right - x] = old[
            top - pm.y : bottom - pm.y, left - pm.x : right - pm.x
        ]
    pm.soma_path = _save_version(result, pm.soma_path)
