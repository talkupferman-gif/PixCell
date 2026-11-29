"""Explicit CPU dataset export and GPU pseudo-label generation jobs."""

import json
from pathlib import Path
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session
from .routes import authorize_request
from annotator_platform.db.session import get_db
from annotator_platform.services.auth import get_current_user
from annotator_platform.services.jobs import create_and_submit_job
from annotator_platform.config import get_settings
from annotator_platform.db.models import (
    Snapshot,
    ProjectMember,
    StackPlane,
    User,
    ModelRegistry,
)

router = APIRouter(dependencies=[Depends(authorize_request)])


class DatasetItem(BaseModel):
    snapshot_id: str
    manifest_json: str
    split: str


class DatasetIn(BaseModel):
    items: list[DatasetItem] = Field(min_length=2)


class PseudoIn(BaseModel):
    model_id: str
    dataset_json: str
    confidence: float = Field(default=0.9, gt=0.5, lt=1)
    calibration: str | None = None


def storage_file(value):
    path = Path(value).resolve()
    if not path.is_relative_to(get_settings().storage_root) or not path.is_file():
        raise HTTPException(422, "File must exist in application storage")
    return str(path)


@router.post("/projects/{project_id}/datasets/prepare")
def prepare(
    project_id: str,
    body: DatasetIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    items = []
    for item in body.items:
        snapshot = db.get(Snapshot, item.snapshot_id)
        if not snapshot or not db.scalar(
            select(ProjectMember).where(
                ProjectMember.project_id == snapshot.project_id,
                ProjectMember.user_id == user.id,
            )
        ):
            raise HTTPException(403)
        manifest = storage_file(item.manifest_json)
        data = json.loads(Path(manifest).read_text())
        if data["stack_id"] != snapshot.stack_id:
            raise HTTPException(422, "Manifest stack identity mismatch")
        if any(p.get("translation_xy", [0, 0]) != [0, 0] for p in data["planes"]):
            raise HTTPException(
                422, "Nonidentity transforms require an aligned annotation viewer"
            )
        planes = db.scalars(
            select(StackPlane)
            .where(StackPlane.stack_id == snapshot.stack_id)
            .order_by(StackPlane.order_index)
        ).all()
        if [p["plane_id"] for p in data["planes"]] != [p.id for p in planes]:
            raise HTTPException(
                422, "Manifest plane IDs/order must match registered planes"
            )
        for plane, entry in zip(planes, data["planes"]):
            path = (
                str((Path(manifest).parent / entry["path"]).resolve())
                if entry["path"]
                else None
            )
            if path != plane.absolute_path:
                raise HTTPException(
                    422, "Manifest source differs from registered image"
                )
        items.append(
            {
                "snapshot_path": snapshot.path,
                "manifest_json": manifest,
                "split": item.split,
            }
        )
    worker = Path(__file__).resolve().parents[1] / "workers" / "dataset_worker.py"
    job = create_and_submit_job(
        db,
        project_id=project_id,
        kind="dataset",
        config={"items": items, "astroseg_path": get_settings().astroseg.package_path},
        user_id=user.id,
        command=["python", str(worker), "--job-dir", "."],
        resources={"gres": ""},
    )
    return {"id": job.id, "status": job.status}


@router.post("/projects/{project_id}/jobs/pseudo-labels")
def pseudo(
    project_id: str,
    body: PseudoIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    model = db.get(ModelRegistry, body.model_id)
    if not model or model.project_id != project_id:
        raise HTTPException(403)
    worker = Path(__file__).resolve().parents[1] / "workers" / "pseudo_worker.py"
    config = {
        "checkpoint": model.checkpoint_path,
        "dataset_json": storage_file(body.dataset_json),
        "confidence": body.confidence,
        "calibration": storage_file(body.calibration) if body.calibration else None,
        "astroseg_path": get_settings().astroseg.package_path,
    }
    job = create_and_submit_job(
        db,
        project_id=project_id,
        kind="pseudo_labels",
        config=config,
        user_id=user.id,
        command=["python", str(worker), "--job-dir", "."],
    )
    return {"id": job.id, "status": job.status}
