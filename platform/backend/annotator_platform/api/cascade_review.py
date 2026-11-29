"""Read-only prediction overlays and explicit, reversible acceptance."""

import hashlib
import io
import json
import sqlite3
import uuid
from pathlib import Path

import numpy as np
from fastapi import APIRouter, Depends, HTTPException, Response
from PIL import Image
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from annotator_platform.db.cascade import CascadeItem
from annotator_platform.db.models import (
    AnnotationOp,
    Cell,
    CellPlaneMask,
    Job,
    SourceStack,
    StackPlane,
    User,
)
from annotator_platform.db.session import get_db
from annotator_platform.services.annotations import bump_revision, get_revision
from annotator_platform.services.auth import get_current_user
from annotator_platform.services.jobs import refresh_job_status
from annotator_platform.services.locking import stack_lock
from annotator_platform.services.masks import (
    load_mask_png,
    mask_storage_path,
    save_mask_png,
)
from annotator_platform.services.recovery import capture

from .routes import authorize_request

router = APIRouter(dependencies=[Depends(authorize_request)])


def result_root(db, stack_id, job_id):
    job = db.get(Job, job_id)
    if (
        not job
        or json.loads(job.config_json).get("stack_id") != stack_id
        or not job.output_path
    ):
        raise HTTPException(404, "Prediction job not found for this stack")
    refresh_job_status(db, job)
    root = Path(job.output_path).resolve()
    result = root.parent / "result.json"
    if not result.is_file():
        raise HTTPException(409, "Prediction is not complete")
    meta = json.loads(result.read_text())
    path = Path(meta["path"]).resolve()
    if not path.is_relative_to(root):
        raise HTTPException(422, "Invalid result path")
    return job, path, meta


def fragment(db, stack_id, job_id, fragment_id):
    job, path, meta = result_root(db, stack_id, job_id)
    if path.name != "reconstruction.json":
        raise HTTPException(422, "Select a segmentation job")
    with sqlite3.connect(path.parent / "work.sqlite") as store:
        row = store.execute(
            "SELECT * FROM fragments WHERE id=?", (fragment_id,)
        ).fetchone()
    if not row:
        raise HTTPException(404)
    fp = Path(row[2]).resolve()
    if not fp.is_relative_to(path.parent):
        raise HTTPException(422)
    config = json.loads(job.config_json)
    manifest = json.loads(Path(config["manifest"]).read_text())
    return row, fp, manifest


@router.get("/stacks/{stack_id}/cascade/jobs")
def jobs(stack_id: str, db: Session = Depends(get_db)):
    stack = db.get(SourceStack, stack_id)
    result = []
    for job in db.scalars(
        select(Job)
        .where(Job.project_id == stack.project_id, Job.kind == "cascade_predict")
        .order_by(Job.created_at.desc())
        .limit(200)
    ):
        cfg = json.loads(job.config_json)
        if cfg.get("stack_id") == stack_id:
            refresh_job_status(db, job)
            result.append(dict(id=job.id, status=job.status, action=cfg["action"]))
    return result


@router.get("/stacks/{stack_id}/cascade/jobs/{job_id}/results")
def results(
    stack_id: str,
    job_id: str,
    offset: int = 0,
    limit: int = 100,
    db: Session = Depends(get_db),
):
    if offset < 0 or not 1 <= limit <= 200:
        raise HTTPException(422)
    job, path, meta = result_root(db, stack_id, job_id)
    if path.name == "boxes.jsonl":
        import itertools

        with path.open() as f:
            rows = [json.loads(s) for s in itertools.islice(f, offset, offset + limit)]
        manifest = json.loads(Path(json.loads(job.config_json)["manifest"]).read_text())
        return dict(
            kind="boxes",
            rows=[
                {**r, "plane_id": manifest["planes"][r["plane_index"]]["plane_id"]}
                for r in rows
            ],
        )
    with sqlite3.connect(path.parent / "work.sqlite") as store:
        records = store.execute(
            "SELECT * FROM fragments ORDER BY center,id LIMIT ? OFFSET ?",
            (limit, offset),
        ).fetchall()
    return dict(
        kind="fragments",
        rows=[
            {**json.loads(Path(r[2]).with_suffix(".json").read_text()), "path": r[0]}
            for r in records
        ],
    )


@router.get(
    "/stacks/{stack_id}/cascade/jobs/{job_id}/fragments/{fragment_id}/planes/{plane_id}"
)
def overlay(
    stack_id: str,
    job_id: str,
    fragment_id: str,
    plane_id: str,
    db: Session = Depends(get_db),
):
    row, path, manifest = fragment(db, stack_id, job_id, fragment_id)
    zi = next(
        (i for i, p in enumerate(manifest["planes"]) if p["plane_id"] == plane_id), None
    )
    if zi is None:
        raise HTTPException(404)
    with np.load(path, allow_pickle=False) as f:
        indices = np.where(f["plane_indices"] == zi)[0]
        if not len(indices):
            raise HTTPException(404)
        mask = (f["probability"][indices[0]] >= 0.5) & f["valid"][indices[0]]
    buf = io.BytesIO()
    Image.fromarray(mask.astype(np.uint8) * 255).save(buf, format="PNG")
    return Response(buf.getvalue(), media_type="image/png")


class Accept(BaseModel):
    cell_id: str | None = None
    grade: int = Field(default=3, ge=0, le=5)
    expected_revision: int = Field(ge=0)
    request_id: str = Field(min_length=1, max_length=64)


@router.post("/stacks/{stack_id}/cascade/jobs/{job_id}/fragments/{fragment_id}/accept")
def accept(
    stack_id: str,
    job_id: str,
    fragment_id: str,
    body: Accept,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    row, path, manifest = fragment(db, stack_id, job_id, fragment_id)
    with stack_lock(stack_id):
        previous = db.scalar(
            select(AnnotationOp).where(
                AnnotationOp.stack_id == stack_id,
                AnnotationOp.client_op_id == body.request_id,
            )
        )
        if previous:
            return dict(replayed=True, revision=previous.result_revision)
        if get_revision(db, stack_id) != body.expected_revision:
            raise HTTPException(
                409, "Annotations changed; refresh and review before accepting"
            )
        target = body.cell_id
        with sqlite3.connect(path.parent.parent / "work.sqlite") as store:
            identity = store.execute(
                "SELECT parent FROM identities WHERE id=?", (row[1],)
            ).fetchone()
        accepted_key = (
            "accepted:"
            + hashlib.sha256(
                f"{job_id}:{identity[0] if identity else row[1]}".encode()
            ).hexdigest()[:32]
        )
        if target is None:
            box = db.scalar(
                select(CascadeItem).where(
                    CascadeItem.stack_id == stack_id,
                    CascadeItem.key == row[1],
                    CascadeItem.kind == "box",
                )
            )
            if box:
                target = json.loads(box.payload)["cell_id"]
            else:
                box = db.scalar(
                    select(CascadeItem).where(
                        CascadeItem.stack_id == stack_id,
                        CascadeItem.key == accepted_key,
                    )
                )
                if box:
                    target = json.loads(box.payload)["cell_id"]
        cell = db.get(Cell, target) if target else None
        if target and (not cell or cell.deleted or cell.stack_id != stack_id):
            raise HTTPException(422, "Invalid target cell")
        new = cell is None
        if new:
            cell = Cell(
                stack_id=stack_id,
                stable_id="accepted-" + uuid.uuid4().hex[:12],
                grade=body.grade,
                origin="accepted_suggestion",
            )
            db.add(cell)
            db.flush()
        before = {cell.id: None} if new else capture(db, stack_id, [cell.id])
        changed = False
        with np.load(path, allow_pickle=False) as f:
            for local, zi in enumerate(f["plane_indices"]):
                if zi < 0:
                    continue
                mask = (f["probability"][local] >= 0.5) & f["valid"][local]
                yy, xx = np.where(mask)
                if not len(xx):
                    continue
                x, y = int(row[3] + xx.min()), int(row[4] + yy.min())
                small = mask[yy.min() : yy.max() + 1, xx.min() : xx.max() + 1]
                pid = manifest["planes"][int(zi)]["plane_id"]
                registered = db.get(StackPlane, pid)
                if not registered or registered.stack_id != stack_id:
                    raise HTTPException(422, "Prediction plane mismatch")
                pm = db.scalar(
                    select(CellPlaneMask).where(
                        CellPlaneMask.cell_id == cell.id, CellPlaneMask.plane_id == pid
                    )
                )
                if pm:
                    x0, y0, x1, y1 = (
                        min(x, pm.x),
                        min(y, pm.y),
                        max(x + small.shape[1], pm.x + pm.width),
                        max(y + small.shape[0], pm.y + pm.height),
                    )
                    if (x1 - x0) * (y1 - y0) > 64_000_000:
                        raise HTTPException(
                            422,
                            "Combined annotation is too large; review in smaller linked regions",
                        )
                    merged = np.zeros((y1 - y0, x1 - x0), bool)
                    merged[
                        pm.y - y0 : pm.y - y0 + pm.height,
                        pm.x - x0 : pm.x - x0 + pm.width,
                    ] = load_mask_png(Path(pm.mask_path))
                    merged[
                        y - y0 : y - y0 + small.shape[0],
                        x - x0 : x - x0 + small.shape[1],
                    ] |= small
                    from annotator_platform.services.annotations import _reframe_soma

                    _reframe_soma(pm, x0, y0, x1 - x0, y1 - y0)
                    small, x, y = merged, x0, y0
                    pm.revision += 1
                else:
                    pm = CellPlaneMask(cell_id=cell.id, plane_id=pid, revision=1)
                    db.add(pm)
                dest = mask_storage_path(stack_id, cell.id, pid)
                save_mask_png(small, dest)
                pm.x, pm.y, pm.width, pm.height = x, y, small.shape[1], small.shape[0]
                pm.mask_path = str(dest)
                pm.provenance = "accepted_suggestion"
                changed = True
        if not changed:
            raise HTTPException(422, "No foreground in this proposal at threshold 0.5")
        cell.grade = body.grade
        cell.revision += 1
        cell.review_status = "human_reviewed"
        meta = json.loads(path.with_suffix(".json").read_text())
        cell.truncated = (
            cell.truncated
            or meta.get("touches_source_boundary", False)
            or meta.get("missing_neighbor", False)
        )
        if new:
            center = manifest["planes"][row[6]]["plane_id"]
            plane = db.get(StackPlane, center)
            r = meta["source_xyxy"]
            box_payload = dict(
                cell_id=cell.id,
                plane_id=center,
                xyxy=[
                    max(0, r[0]),
                    max(0, r[1]),
                    min(plane.width, r[2]),
                    min(plane.height, r[3]),
                ],
                target_xy=meta["target_xy"],
                origin="accepted_suggestion",
            )
            db.add(
                CascadeItem(
                    stack_id=stack_id,
                    key=accepted_key,
                    kind="box",
                    version=1,
                    payload=json.dumps(box_payload),
                )
            )
        db.flush()
        rev = bump_revision(db, stack_id)
        payload = dict(
            cell_id=cell.id,
            job_id=job_id,
            fragment_id=fragment_id,
            _before_state=before,
            _after_state=capture(db, stack_id, [cell.id]),
        )
        db.add(
            AnnotationOp(
                stack_id=stack_id,
                user_id=user.id,
                client_op_id=body.request_id,
                base_revision=body.expected_revision,
                result_revision=rev,
                op_type="cascade_accept",
                payload_json=json.dumps(payload),
                status="applied",
            )
        )
        db.commit()
        return dict(cell_id=cell.id, revision=rev)
