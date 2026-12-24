"""Bounded, read-only base/current/proposed previews over actual source pixels."""

import io, json
from pathlib import Path
import numpy as np
from PIL import Image, ImageFilter
from fastapi import HTTPException
from sqlalchemy import select
from annotator_platform.db.models import AnnotationOp, StackPlane
from .recovery import capture, touched
from .annotations import get_revision

SUPPORTED = {
    "add_to_cell",
    "erase",
    "grade",
    "delete",
    "set_notes",
    "set_soma_status",
    "branch_trace",
}


def states(db, stack_id, op_id, user_id):
    op = db.get(AnnotationOp, op_id)
    if (
        not op
        or op.stack_id != stack_id
        or op.user_id != user_id
        or op.status != "conflict"
    ):
        raise HTTPException(404)
    payload = json.loads(op.payload_json)
    if op.op_type not in SUPPORTED:
        raise HTTPException(
            422,
            "This operation requires manual inspection of its affected cells; no approximate preview is shown",
        )
    identities = touched(db, stack_id, op.op_type, payload)
    current = capture(db, stack_id, identities)
    base = {}
    prior = db.scalars(
        select(AnnotationOp)
        .where(
            AnnotationOp.stack_id == stack_id,
            AnnotationOp.result_revision <= op.base_revision,
            AnnotationOp.status == "applied",
        )
        .order_by(AnnotationOp.result_revision.desc())
    ).all()
    for identity in identities:
        found = False
        for old in prior:
            previous = json.loads(old.payload_json).get("_after_state", {})
            if identity in previous:
                base[identity] = previous[identity]
                found = True
                break
        if not found:
            base[identity] = None
    plane_id = payload.get("plane_id")
    if plane_id is None:
        masks = [p for state in current.values() if state for p in state["planes"]]
        if not masks:
            raise HTTPException(422, "No mask plane available for preview")
        plane_id = masks[0]["plane_id"]
    plane = db.get(StackPlane, plane_id)
    if not plane or plane.stack_id != stack_id or plane.missing:
        raise HTTPException(422, "Preview plane unavailable")
    coordinates = list(payload.get("points", payload.get("centerline", [])))
    for value in list(current.values()) + list(base.values()):
        if value:
            for pm in value["planes"]:
                if pm["plane_id"] == plane_id:
                    coordinates.extend(
                        [
                            [pm["x"], pm["y"]],
                            [pm["x"] + pm["width"], pm["y"] + pm["height"]],
                        ]
                    )
    if not coordinates:
        raise HTTPException(422, "No geometry for preview")
    points = np.asarray(coordinates, float)
    if not np.isfinite(points).all():
        raise HTTPException(422, "Invalid preview coordinates")
    pad = max(12, max(payload.get("radii", [0])) + 2)
    left, top = np.floor(points.min(0) - pad).astype(int)
    right, bottom = np.ceil(points.max(0) + pad).astype(int)
    left, top = max(0, int(left)), max(0, int(top))
    right, bottom = min(plane.width, int(right)), min(plane.height, int(bottom))
    if right - left > 2048 or bottom - top > 2048:
        raise HTTPException(
            422,
            "Affected geometry exceeds the bounded preview budget; inspect the edit in the main viewer",
        )
    if right <= left or bottom <= top:
        raise HTTPException(422, "Geometry outside source image")
    return (
        op,
        payload,
        base,
        current,
        plane,
        (left, top, right - left, bottom - top),
        get_revision(db, stack_id),
    )


def render(db, stack_id, op_id, user_id, variant):
    if variant not in {"base", "current", "proposed"}:
        raise HTTPException(422, "Unknown preview variant")
    op, payload, base, current, plane, bounds, revision = states(
        db, stack_id, op_id, user_id
    )
    x, y, width, height = bounds
    from .slides import get_slide_service

    background = Image.open(
        io.BytesIO(
            get_slide_service().read_tile(
                Path(plane.absolute_path), 0, x, y, width, height, "png"
            )
        )
    ).convert("RGB")
    mask = np.zeros((height, width), bool)
    for value in (base if variant == "base" else current).values():
        if not value:
            continue
        for pm in value["planes"]:
            if pm["plane_id"] != plane.id:
                continue
            left, top = max(x, pm["x"]), max(y, pm["y"])
            right, bottom = (
                min(x + width, pm["x"] + pm["width"]),
                min(y + height, pm["y"] + pm["height"]),
            )
            if right <= left or bottom <= top:
                continue
            image = Image.open(pm["mask_path"])
            patch = (
                np.asarray(
                    image.crop(
                        (
                            left - pm["x"],
                            top - pm["y"],
                            right - pm["x"],
                            bottom - pm["y"],
                        )
                    )
                )
                > 0
            )
            mask[top - y : bottom - y, left - x : right - x] |= patch
    if variant == "proposed":
        from .masks import closed_loop_mask, branch_trace_mask, brush_stroke_mask

        if op.op_type in {"add_to_cell", "erase"}:
            points = [tuple(p) for p in payload["points"]]
            if payload.get("radius") is not None:
                patch = brush_stroke_mask(points, float(payload["radius"]), x, y, width, height)
            else:
                patch = closed_loop_mask(points, x, y, width, height)
            mask = (mask & ~patch) if op.op_type == "erase" else (mask | patch)
        elif op.op_type == "branch_trace":
            mask |= branch_trace_mask(
                [tuple(p) for p in payload["centerline"]],
                payload["radii"],
                x,
                y,
                width,
                height,
            )
        elif op.op_type == "delete":
            mask[:] = False
    color = {
        "base": (90, 170, 255),
        "current": (100, 220, 140),
        "proposed": (255, 175, 65),
    }[variant]
    alpha = Image.fromarray(mask.astype(np.uint8) * 100)
    background = Image.composite(
        Image.new("RGB", background.size, color), background, alpha
    )
    outline = Image.fromarray(mask.astype(np.uint8) * 255).filter(
        ImageFilter.FIND_EDGES
    )
    background = Image.composite(
        Image.new("RGB", background.size, color), background, outline
    )
    background.thumbnail((640, 480))
    buffer = io.BytesIO()
    background.save(buffer, format="PNG")
    return buffer.getvalue(), revision
