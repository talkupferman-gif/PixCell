"""Two-stage annotation, frozen datasets and scheduled model jobs."""

from __future__ import annotations

import hashlib
import json
import math
import shutil
import uuid
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from annotator_platform.config import get_settings
from annotator_platform.db.cascade import CascadeEvent, CascadeItem
from annotator_platform.db.models import (
    Cell,
    CellPlaneMask,
    CoverageRegion,
    ModelRegistry,
    ProjectMember,
    SourceStack,
    StackPlane,
    User,
)
from annotator_platform.db.session import get_db
from annotator_platform.services.annotations import get_revision
from annotator_platform.services.auth import get_current_user
from annotator_platform.services.jobs import create_and_submit_job
from annotator_platform.services.locking import stack_lock

from .routes import authorize_request

router = APIRouter(dependencies=[Depends(authorize_request)])


def item_dict(row):
    return dict(
        key=row.key, kind=row.kind, version=row.version, payload=json.loads(row.payload)
    )


def membership(db, stack_id, user):
    stack = db.get(SourceStack, stack_id)
    if not stack or not db.scalar(
        select(ProjectMember).where(
            ProjectMember.project_id == stack.project_id,
            ProjectMember.user_id == user.id,
        )
    ):
        raise HTTPException(403, "Stack membership required")
    return stack


class Edit(BaseModel):
    kind: Literal["box", "coverage", "review", "settings"]
    base_version: int = Field(ge=0)
    request_id: str = Field(min_length=1, max_length=64)
    payload: dict


def validate_item(db, stack_id, kind, p):
    p = dict(p)

    def numbers(values, length):
        return (
            isinstance(values, list)
            and len(values) == length
            and all(type(v) in (int, float) and math.isfinite(v) for v in values)
        )

    for key in (
        "deleted",
        "complete",
        "absent",
        "order_confirmed",
        "alignment_reviewed",
    ):
        if key in p and type(p[key]) is not bool:
            raise HTTPException(422, f"{key} must be true or false")
    if kind == "settings":
        if not isinstance(p.get("donor_id", ""), str):
            raise HTTPException(422, "Donor ID must be text")
        p["donor_id"] = p.get("donor_id", "").strip()
        spacing = p.get("pixel_size_um")
        if spacing is not None and (
            not numbers(spacing, 2) or any(v <= 0 for v in spacing)
        ):
            raise HTTPException(422, "Spacing must be positive [x,y] or unknown")
        if p.get("depth_mode", "unverified") not in (
            "unverified",
            "projection",
            "optical_3d",
        ):
            raise HTTPException(422, "Invalid depth mode")
        if p.get("split", "train") not in ("train", "val", "test"):
            raise HTTPException(422, "Invalid donor split")
        z = p.get("z_um")
        if z is not None:
            count = len(
                db.scalars(
                    select(StackPlane).where(StackPlane.stack_id == stack_id)
                ).all()
            )
            if not numbers(z, count) or any(b <= a for a, b in zip(z, z[1:])):
                raise HTTPException(
                    422, "z positions must be increasing, one per registered plane"
                )
        return p
    if not isinstance(p.get("plane_id"), str) or (
        p.get("cell_id") is not None and not isinstance(p["cell_id"], str)
    ):
        raise HTTPException(422, "Plane and cell IDs must be strings")
    plane = db.get(StackPlane, p.get("plane_id"))
    if not plane or plane.stack_id != stack_id or plane.missing:
        raise HTTPException(422, "Invalid annotation plane")
    if kind in {"box", "coverage"}:
        r = p.get("xyxy", [])
        if not numbers(r, 4) or not (
            0 <= r[0] < r[2] <= plane.width and 0 <= r[1] < r[3] <= plane.height
        ):
            raise HTTPException(422, "Rectangle must be inside the native image")
    if kind == "coverage" and p.get("coverage_kind") not in (
        "detector_complete",
        "background",
        "uncertain",
    ):
        raise HTTPException(422, "Invalid detector coverage kind")
    if kind == "box":
        point, r = p.get("target_xy", []), p["xyxy"]
        if not numbers(point, 2) or not (
            r[0] <= point[0] < r[2] and r[1] <= point[1] < r[3]
        ):
            raise HTTPException(422, "Target point must lie inside box")
        if not p.get("cell_id"):
            cell = Cell(
                stack_id=stack_id, stable_id="target-" + uuid.uuid4().hex[:12], grade=0
            )
            db.add(cell)
            db.flush()
            p["cell_id"] = cell.id
    if kind in {"box", "review"}:
        cell = db.get(Cell, p.get("cell_id"))
        if not cell or cell.stack_id != stack_id or cell.deleted:
            raise HTTPException(422, "Target cell must belong to stack")
    if kind == "review":
        mask = db.scalar(
            select(CellPlaneMask).where(
                CellPlaneMask.cell_id == cell.id, CellPlaneMask.plane_id == plane.id
            )
        )
        p["mask_revision"] = mask.revision if mask else 0
        p["mask_path_at_review"] = mask.mask_path if mask else None
        p["complete"] = bool(p.get("complete"))
        p["absent"] = bool(p.get("absent"))
        if p["absent"] and mask:
            raise HTTPException(422, "Erase the mask before marking target absent")
    return p


@router.get("/stacks/{stack_id}/cascade")
def state(
    stack_id: str, request: Request, response: Response, db: Session = Depends(get_db)
):
    revision = get_revision(db, stack_id)
    count, version = db.execute(
        select(
            func.count(CascadeItem.id), func.coalesce(func.sum(CascadeItem.version), 0)
        ).where(CascadeItem.stack_id == stack_id)
    ).one()
    etag = f'"{stack_id}:{revision}:{count}:{version}"'
    headers = {
        "ETag": etag,
        "Cache-Control": "private, no-cache",
        "Vary": "Authorization",
    }
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    response.headers.update(headers)
    items = db.scalars(
        select(CascadeItem).where(CascadeItem.stack_id == stack_id)
    ).all()
    cells = db.scalars(
        select(Cell).where(Cell.stack_id == stack_id, Cell.deleted == False)
    ).all()
    return dict(
        items=[item_dict(i) for i in items],
        revision=revision,
        cells=[
            dict(id=c.id, stable_id=c.stable_id, grade=c.grade, truncated=c.truncated)
            for c in cells
        ],
    )


@router.put("/stacks/{stack_id}/cascade/items/{key}")
def edit(
    stack_id: str,
    key: str,
    body: Edit,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if len(key) > 128:
        raise HTTPException(422)
    with stack_lock(stack_id):
        prior = db.scalar(
            select(CascadeEvent).where(
                CascadeEvent.stack_id == stack_id,
                CascadeEvent.request_id == body.request_id,
            )
        )
        if prior:
            return dict(
                version=prior.version, payload=json.loads(prior.after), replayed=True
            )
        row = db.scalar(
            select(CascadeItem).where(
                CascadeItem.stack_id == stack_id, CascadeItem.key == key
            )
        )
        if body.base_version != (row.version if row else 0):
            raise HTTPException(
                409,
                dict(
                    message="Concurrent edit: compare current and proposed values before retrying",
                    current=item_dict(row) if row else None,
                    proposed=body.payload,
                ),
            )
        if row and row.kind != body.kind:
            raise HTTPException(422, "Cannot change item type")
        if body.kind == "settings" and key != "settings":
            raise HTTPException(422, "Settings use the settings key")
        payload = validate_item(db, stack_id, body.kind, body.payload)
        if (
            body.kind == "review"
            and key != f"review:{payload['cell_id']}:{payload['plane_id']}"
        ):
            raise HTTPException(422, "Review key must identify the cell and plane")
        before = row.payload if row else "null"
        if not row:
            row = CascadeItem(
                stack_id=stack_id, key=key, kind=body.kind, version=0, payload="{}"
            )
            db.add(row)
        row.payload, row.version = json.dumps(payload, allow_nan=False), row.version + 1
        db.add(
            CascadeEvent(
                stack_id=stack_id,
                request_id=body.request_id,
                item_key=key,
                user_id=user.id,
                before=before,
                after=row.payload,
                version=row.version,
            )
        )
        db.commit()
        return item_dict(row)


@router.get("/stacks/{stack_id}/cascade/history")
def history(stack_id: str, db: Session = Depends(get_db)):
    rows = db.scalars(
        select(CascadeEvent)
        .where(CascadeEvent.stack_id == stack_id)
        .order_by(CascadeEvent.created_at.desc())
        .limit(100)
    ).all()
    return [
        dict(
            id=r.id,
            key=r.item_key,
            version=r.version,
            user_id=r.user_id,
            before=json.loads(r.before),
            after=json.loads(r.after),
        )
        for r in rows
    ]


def export_stack(db, stack, output):
    output.mkdir(parents=True, exist_ok=False)
    items = [
        item_dict(r)
        for r in db.scalars(select(CascadeItem).where(CascadeItem.stack_id == stack.id))
    ]
    settings = next((r["payload"] for r in items if r["kind"] == "settings"), {})
    if not settings.get("order_confirmed") or not settings.get("donor_id"):
        raise HTTPException(422, "Confirm order and real donor identity in stack setup")
    planes = db.scalars(
        select(StackPlane)
        .where(StackPlane.stack_id == stack.id)
        .order_by(StackPlane.order_index)
    ).all()
    dims = {(p.width, p.height) for p in planes if not p.missing}
    if len(dims) != 1:
        raise HTTPException(
            422, "Planes need equal registered dimensions; align images first"
        )
    zs = settings.get("z_um")
    manifest = dict(
        format="astroseg-cascade-stack",
        schema_version=1,
        stack_id=stack.id,
        dimensions_xy=list(next(iter(dims))),
        order_confirmed=True,
        alignment_reviewed=bool(settings.get("alignment_reviewed")),
        pixel_size_um=settings.get("pixel_size_um"),
        depth_mode=settings.get("depth_mode", "unverified"),
        planes=[
            dict(
                plane_id=p.id,
                path=p.absolute_path if not p.missing else None,
                z_um=zs[i] if zs is not None else None,
                translation_xy=[0, 0],
            )
            for i, p in enumerate(planes)
        ],
    )
    labels = dict(
        schema_version=1,
        stack_id=stack.id,
        boxes=[],
        cells=[],
        coverage=[],
        provenance=dict(
            annotation_revision=get_revision(db, stack.id),
            item_versions={r["key"]: r["version"] for r in items},
        ),
    )
    labels["mask_coverage"] = [
        dict(
            plane_id=r.plane_id,
            kind=r.kind,
            xyxy=[r.x, r.y, r.x + r.width, r.y + r.height],
        )
        for r in db.scalars(
            select(CoverageRegion).where(CoverageRegion.stack_id == stack.id)
        )
    ]
    cells = db.scalars(
        select(Cell).where(Cell.stack_id == stack.id, Cell.deleted == False)
    ).all()
    by_id = {c.id: c for c in cells}
    for r in items:
        p = r["payload"]
        if p.get("deleted"):
            continue
        if r["kind"] == "box" and p["cell_id"] in by_id:
            labels["boxes"].append(
                {**p, "id": r["key"], "grade": by_id[p["cell_id"]].grade}
            )
        if r["kind"] == "coverage":
            labels["coverage"].append({**p, "kind": p["coverage_kind"]})
    for c in cells:
        record = dict(cell_id=c.id, grade=c.grade, truncated=c.truncated, planes=[])
        for plane in planes:
            pm = db.scalar(
                select(CellPlaneMask).where(
                    CellPlaneMask.cell_id == c.id, CellPlaneMask.plane_id == plane.id
                )
            )
            review = next(
                (
                    r["payload"]
                    for r in items
                    if r["kind"] == "review"
                    and not r["payload"].get("deleted")
                    and r["payload"]["cell_id"] == c.id
                    and r["payload"]["plane_id"] == plane.id
                ),
                {},
            )
            reviewed = review.get("mask_revision") == (
                pm.revision if pm else 0
            ) and review.get("mask_path_at_review") == (pm.mask_path if pm else None)
            if pm:
                pr = dict(
                    plane_id=plane.id,
                    origin_xy=[pm.x, pm.y],
                    complete=bool(reviewed and review.get("complete")),
                    soma_known=bool(pm.soma_path) or c.soma_status == "known_absent",
                )
                for key, source in (
                    ("mask_path", pm.mask_path),
                    ("soma_path", pm.soma_path),
                ):
                    if source:
                        name = (
                            hashlib.sha256(
                                f"{c.id}:{plane.id}:{key}".encode()
                            ).hexdigest()[:16]
                            + ".png"
                        )
                        shutil.copyfile(source, output / name)
                        pr[key] = name
                record["planes"].append(pr)
            elif reviewed and review.get("absent"):
                record["planes"].append(
                    dict(plane_id=plane.id, origin_xy=[0, 0], complete=True, presence=0)
                )
        labels["cells"].append(record)
    (output / "stack.json").write_text(json.dumps(manifest, indent=2))
    (output / "annotations.json").write_text(json.dumps(labels, indent=2))
    return dict(
        manifest=f"{output.name}/stack.json",
        annotations=f"{output.name}/annotations.json",
        donor_id=settings["donor_id"],
        split=settings.get("split", "train"),
    )


class Freeze(BaseModel):
    stack_ids: list[str] = Field(min_length=1)


@router.post("/projects/{project_id}/cascade/datasets")
def freeze(
    project_id: str,
    body: Freeze,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    stacks = [membership(db, sid, user) for sid in body.stack_ids]
    if len(set(body.stack_ids)) != len(body.stack_ids):
        raise HTTPException(422, "Duplicate stack")
    root = (
        get_settings().storage_root / "cascade_datasets" / project_id / uuid.uuid4().hex
    )
    root.mkdir(parents=True)
    entries = []
    for index, stack in enumerate(stacks):
        with stack_lock(stack.id):
            entries.append(export_stack(db, stack, root / f"s{index}"))
    donors = {}
    for e in entries:
        if e["donor_id"] in donors and donors[e["donor_id"]] != e["split"]:
            raise HTTPException(422, "Donor leakage across splits")
        donors[e["donor_id"]] = e["split"]
    (root / "dataset.json").write_text(
        json.dumps(
            dict(format="astroseg-cascade-dataset", schema_version=1, stacks=entries),
            indent=2,
        )
    )
    return dict(id=root.name, path=str(root / "dataset.json"), stacks=entries)


@router.get("/projects/{project_id}/cascade/datasets")
def datasets(project_id: str):
    root = get_settings().storage_root / "cascade_datasets" / project_id
    return [
        dict(id=p.parent.name, **json.loads(p.read_text()))
        for p in root.glob("*/dataset.json")
    ]


class Run(BaseModel):
    action: Literal[
        "train_detector", "train_segmenter", "detect", "segment", "predict_stack"
    ]
    dataset_id: str | None = None
    stack_id: str | None = None
    detector_id: str | None = None
    segmenter_id: str | None = None
    init_from_model_id: str | None = None
    config: dict = Field(default_factory=dict)


@router.post("/projects/{project_id}/cascade/jobs")
def submit(
    project_id: str,
    body: Run,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    settings = get_settings()
    config = dict(
        action=body.action,
        astroseg_path=str(settings.astroseg.package_path),
        config=body.config,
    )
    if body.action.startswith("train_"):
        did = body.dataset_id or ""
        if len(did) != 32 or any(c not in "0123456789abcdef" for c in did):
            raise HTTPException(422, "Select a frozen dataset")
        dataset = (
            settings.storage_root
            / "cascade_datasets"
            / project_id
            / did
            / "dataset.json"
        )
        if not dataset.is_file():
            raise HTTPException(404, "Dataset missing")
        # Recheck membership for every stack, including another project's validation donor.
        meta = json.loads(dataset.read_text())
        for e in meta["stacks"]:
            source = json.loads((dataset.parent / e["manifest"]).read_text())
            membership(db, source["stack_id"], user)
        config["dataset"] = str(dataset)
    else:
        stack = membership(db, body.stack_id, user)
        if stack.project_id != project_id:
            raise HTTPException(422, "Stack/project mismatch")
        root = settings.storage_root / "cascade_inputs" / uuid.uuid4().hex
        with stack_lock(stack.id):
            export_stack(db, stack, root)
        config.update(
            manifest=str(root / "stack.json"),
            annotations=str(root / "annotations.json"),
            stack_id=stack.id,
        )
    for key, stage in (
        ("detector_id", "detector"),
        ("segmenter_id", "segmenter"),
        ("init_from_model_id", body.action.removeprefix("train_")),
    ):
        mid = getattr(body, key)
        if mid:
            model = db.get(ModelRegistry, mid)
            if (
                not model
                or model.project_id != project_id
                or model.architecture != "cascade_" + stage
            ):
                raise HTTPException(
                    422, f"Select a compatible {stage} model in this project"
                )
            config[key.replace("_id", "_checkpoint")] = model.checkpoint_path
    required = {
        "detect": ["detector_checkpoint"],
        "segment": ["segmenter_checkpoint"],
        "predict_stack": ["detector_checkpoint", "segmenter_checkpoint"],
    }.get(body.action, [])
    if any(k not in config for k in required):
        raise HTTPException(422, "Required model selection missing")
    worker = Path(__file__).resolve().parents[1] / "workers" / "cascade_worker.py"
    job = create_and_submit_job(
        db,
        project_id=project_id,
        kind="train" if body.action.startswith("train_") else "cascade_predict",
        config=config,
        user_id=user.id,
        command=["python", str(worker), "--job-dir", "."],
    )
    return dict(id=job.id, status=job.status)
