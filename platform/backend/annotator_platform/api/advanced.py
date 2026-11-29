"""History, explicit conflict resolution, snapshot restore, and ROI review APIs."""

import json
from pathlib import Path
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session
from annotator_platform.api.routes import authorize_request
from annotator_platform.db.session import get_db
from annotator_platform.services.auth import get_current_user
from annotator_platform.db.models import AnnotationOp, Snapshot, User
from annotator_platform.services import recovery

router = APIRouter(dependencies=[Depends(authorize_request)])


@router.get("/stacks/{stack_id}/snapshots/{snapshot_id}/cells")
def snapshot_cells(
    stack_id: str,
    snapshot_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    snapshot = db.get(Snapshot, snapshot_id)
    if not snapshot or snapshot.stack_id != stack_id:
        raise HTTPException(404)
    meta = json.loads((Path(snapshot.path) / "snapshot.json").read_text())
    return [
        {
            "id": cell["id"],
            "stable_id": cell["stable_id"],
            "grade": cell["grade"],
            "planes": len(cell["planes"]),
        }
        for cell in meta["cells"]
    ]


@router.get(
    "/stacks/{stack_id}/suggestions/{suggestion_id}/cells/{cell_id}/planes/{plane_id}"
)
def suggestion_mask(
    stack_id: str,
    suggestion_id: str,
    cell_id: str,
    plane_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    import io
    import numpy as np
    import zarr
    from PIL import Image
    from fastapi import Response
    from annotator_platform.db.models import SuggestionSet, StackPlane

    suggestion = db.get(SuggestionSet, suggestion_id)
    if not suggestion or suggestion.stack_id != stack_id:
        raise HTTPException(404)
    planes = db.scalars(
        select(StackPlane)
        .where(StackPlane.stack_id == stack_id)
        .order_by(StackPlane.order_index)
    ).all()
    indices = {p.id: i for i, p in enumerate(planes)}
    if plane_id not in indices:
        raise HTTPException(404)
    root = zarr.open_group(suggestion.path, "r")
    for group in root["cells"].values():
        if group.attrs["cell_id"] != cell_id:
            continue
        z0, _, _ = group.attrs["bbox_zyx"]
        index = indices[plane_id] - z0
        if not 0 <= index < group["mask"].shape[0]:
            raise HTTPException(404)
        if group["mask"].shape[1] * group["mask"].shape[2] > 4_000_000:
            raise HTTPException(422, "Mask exceeds interactive budget")
        buffer = io.BytesIO()
        Image.fromarray(np.asarray(group["mask"][index], dtype=np.uint8) * 255).save(
            buffer, format="PNG"
        )
        return Response(buffer.getvalue(), media_type="image/png")
    raise HTTPException(404)


class InverseIn(BaseModel):
    client_op_id: str


class ResolutionIn(BaseModel):
    choice: str
    expected_revision: int


class RestoreIn(BaseModel):
    cell_ids: list[str]
    expected_revision: int
    client_op_id: str


@router.get("/stacks/{stack_id}/history")
def history(
    stack_id: str,
    after: int = 0,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    records = db.scalars(
        select(AnnotationOp)
        .where(AnnotationOp.stack_id == stack_id, AnnotationOp.result_revision >= after)
        .order_by(AnnotationOp.created_at.desc())
        .limit(200)
    ).all()
    return [
        {
            "id": o.id,
            "user_id": o.user_id,
            "type": o.op_type,
            "status": o.status,
            "revision": o.result_revision,
            "timestamp": o.created_at.isoformat(),
            "can_undo": o.user_id == user.id
            and o.status == "applied"
            and "_before_state" in json.loads(o.payload_json),
            "can_resolve": o.user_id == user.id and o.status == "conflict",
            "payload": {
                k: v
                for k, v in json.loads(o.payload_json).items()
                if not k.startswith("_")
            },
        }
        for o in records
    ]


@router.get("/stacks/{stack_id}/conflicts/{op_id}/preview")
def conflict_preview_metadata(
    stack_id: str,
    op_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    from annotator_platform.services.conflict_preview import states
    from annotator_platform.services.locking import stack_lock

    with stack_lock(stack_id):
        op, payload, base, current, plane, bounds, revision = states(
            db, stack_id, op_id, user.id
        )

    def labels(state):
        return [
            {
                "cell_id": identity,
                "grade": value["cell"]["grade"],
                "notes": value["cell"]["notes"],
                "soma_status": value["cell"]["soma_status"],
            }
            for identity, value in state.items()
            if value
        ]

    proposed = labels(current)
    for cell in proposed:
        for key in ("grade", "notes", "soma_status"):
            if key in payload:
                cell[key] = payload[key]
    if op.op_type == "delete":
        proposed = []
    return {
        "revision": revision,
        "base_revision": op.base_revision,
        "plane_id": plane.id,
        "z_um": plane.z_um,
        "bounds_xywh": bounds,
        "base_available": all(value is not None for value in base.values()),
        "base": labels(base),
        "current": labels(current),
        "proposed": proposed,
        "operation": op.op_type,
    }


@router.get("/stacks/{stack_id}/conflicts/{op_id}/preview/{variant}")
def conflict_preview_image(
    stack_id: str,
    op_id: str,
    variant: str,
    expected_revision: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    from fastapi import Response
    from annotator_platform.services.conflict_preview import render
    from annotator_platform.services.locking import stack_lock
    from annotator_platform.services.annotations import get_revision

    with stack_lock(stack_id):
        if get_revision(db, stack_id) != expected_revision:
            raise HTTPException(
                409, "Annotations changed while loading preview; refresh the comparison"
            )
        png, revision = render(db, stack_id, op_id, user.id, variant)
    return Response(
        png,
        media_type="image/png",
        headers={"Cache-Control": "no-store", "X-Annotation-Revision": str(revision)},
    )


@router.post("/stacks/{stack_id}/ops/{op_id}/inverse")
async def inverse(
    stack_id: str,
    op_id: str,
    body: InverseIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    result = recovery.invert(db, stack_id, op_id, user.id, body.client_op_id)
    from .ws import _broadcast

    await _broadcast(
        stack_id, {"type": "op_applied", "revision": result["result_revision"]}, None
    )
    return result


@router.post("/stacks/{stack_id}/conflicts/{op_id}/resolve")
async def resolve(
    stack_id: str,
    op_id: str,
    body: ResolutionIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    result = recovery.resolve_conflict(
        db, stack_id, op_id, user.id, body.choice, body.expected_revision
    )
    from .ws import _broadcast

    await _broadcast(stack_id, {"type": "op_applied"}, None)
    return result


@router.post("/stacks/{stack_id}/snapshots/{snapshot_id}/restore")
async def restore(
    stack_id: str,
    snapshot_id: str,
    body: RestoreIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    from annotator_platform.services.locking import stack_lock
    from annotator_platform.services.annotations import get_revision, bump_revision

    snapshot = db.get(Snapshot, snapshot_id)
    if not snapshot or snapshot.stack_id != stack_id:
        raise HTTPException(404)
    meta = json.loads((Path(snapshot.path) / "snapshot.json").read_text())
    selected = {c["id"]: c for c in meta["cells"] if c["id"] in body.cell_ids}
    if len(selected) != len(set(body.cell_ids)):
        raise HTTPException(422, "Selected cells not found in snapshot")
    with stack_lock(stack_id):
        existing = db.scalar(
            select(AnnotationOp).where(
                AnnotationOp.stack_id == stack_id,
                AnnotationOp.client_op_id == body.client_op_id,
            )
        )
        if existing:
            return {
                "status": existing.status,
                "op_id": existing.id,
                "result_revision": existing.result_revision,
            }
        if get_revision(db, stack_id) != body.expected_revision:
            raise HTTPException(409, "Review latest revision before restoring")
        before = recovery.capture(db, stack_id, body.cell_ids)
        state = {}
        import uuid

        for identity, record in selected.items():
            cell = {k: v for k, v in record.items() if k != "planes"}
            cell["stack_id"] = stack_id
            cell["deleted"] = False
            masks = []
            for p in record["planes"]:
                masks.append(
                    {
                        "id": str(uuid.uuid4()),
                        "cell_id": identity,
                        "plane_id": p["plane_id"],
                        "x": p["x"],
                        "y": p["y"],
                        "width": p["width"],
                        "height": p["height"],
                        "mask_path": str(Path(snapshot.path) / "masks" / p["mask"]),
                        "soma_path": str(Path(snapshot.path) / "masks" / p["soma"])
                        if p.get("soma")
                        else None,
                        "provenance": p.get("provenance", "manual"),
                    }
                )
            state[identity] = {"cell": cell, "planes": masks}
        recovery.restore_state(db, stack_id, state)
        revision = bump_revision(db, stack_id)
        op = AnnotationOp(
            stack_id=stack_id,
            user_id=user.id,
            client_op_id=body.client_op_id,
            base_revision=body.expected_revision,
            result_revision=revision,
            op_type="snapshot_restore",
            payload_json=json.dumps(
                {
                    "_before_state": before,
                    "_after_state": recovery.capture(db, stack_id, body.cell_ids),
                }
            ),
            status="applied",
        )
        db.add(op)
        db.commit()
        result = {"status": "applied", "op_id": op.id, "result_revision": revision}
    from .ws import _broadcast

    await _broadcast(stack_id, {"type": "op_applied", "revision": revision}, None)
    return result
