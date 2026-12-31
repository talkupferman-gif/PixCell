"""Part-2 models: registry, infer runs, proposal review, and train Save/Discard."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from annotator_platform.api.routes import authorize_request
from annotator_platform.db.models import User
from annotator_platform.db.session import get_db
from annotator_platform.db.simple_flow import CellSet
from annotator_platform.services.auth import get_current_user
from annotator_platform.services.masks import NPY_MEDIA_TYPE
from annotator_platform.services.part2 import registry, runs as part2_runs, train as part2_train
from annotator_platform.services.part2.hyperparams import schema
from annotator_platform.services.part2.train import complete_cells

router = APIRouter(dependencies=[Depends(authorize_request)])


def _project_member(db: Session, project_id: str, user: User):
    from annotator_platform.api.simple_flow import _membership_project

    return _membership_project(db, project_id, user)


@router.get("/models/part2/{model_id}/history")
def model_history(model_id: str, db: Session = Depends(get_db)):
    try:
        return registry.list_model_history(db, model_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.delete("/models/part2/{model_id}")
def delete_model(model_id: str, db: Session = Depends(get_db)):
    try:
        return registry.delete_model(db, model_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.get("/projects/{project_id}/part2/train/defaults")
def train_defaults(
    project_id: str,
    model_id: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    _project_member(db, project_id, user)
    catalog = registry.list_models(db)
    cells = complete_cells(db, project_id)
    return dict(
        cells=cells,
        cell_ids=[row["id"] for row in cells],
        schema=schema(),
        models=catalog["models"],
        family="cellpose-sam",
        model_id=model_id,
    )


class TrainIn(BaseModel):
    model_id: str
    cell_ids: list[str]
    hyperparameters: dict[str, Any] | None = None
    name_hint: str | None = None


@router.post("/projects/{project_id}/part2/train")
def start_train(
    project_id: str,
    body: TrainIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    _project_member(db, project_id, user)
    try:
        return part2_train.start_train(
            db,
            project_id,
            user,
            model_id=body.model_id,
            cell_ids=body.cell_ids,
            hyperparameters=body.hyperparameters,
            name_hint=body.name_hint,
        )
    except (LookupError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/part2/train/{train_id}")
def train_status(train_id: str, db: Session = Depends(get_db)):
    try:
        return part2_train.train_status(db, train_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


class SaveIn(BaseModel):
    name: str


@router.post("/part2/train/{train_id}/save")
def save_train(train_id: str, body: SaveIn, db: Session = Depends(get_db)):
    try:
        return part2_train.save_train(db, train_id, body.name)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/part2/train/{train_id}/discard")
def discard_train(train_id: str, db: Session = Depends(get_db)):
    try:
        return part2_train.discard_train(db, train_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc


class RunIn(BaseModel):
    model_id: str
    scope: Literal["cell", "project"] = "cell"
    cell_id: str | None = None


@router.post("/projects/{project_id}/part2/runs")
def start_project_run(
    project_id: str,
    body: RunIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    _project_member(db, project_id, user)
    from sqlalchemy import select

    if body.scope == "cell":
        if not body.cell_id:
            raise HTTPException(422, "cell_id is required")
        cell_ids = [body.cell_id]
    else:
        cell_ids = [
            row.id
            for row in db.scalars(select(CellSet).where(CellSet.project_id == project_id))
        ]
    try:
        return part2_runs.start_run(
            db, project_id, user, model_id=body.model_id, cell_ids=cell_ids, scope=body.scope
        )
    except (LookupError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/part2/runs/{run_id}")
def run_status(run_id: str, db: Session = Depends(get_db)):
    try:
        return part2_runs.run_status(db, run_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.get("/cell-sets/{cell_id}/part2/runs")
def cell_runs(cell_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    cell = db.get(CellSet, cell_id)
    if not cell:
        raise HTTPException(404)
    _project_member(db, cell.project_id, user)
    return part2_runs.list_cell_runs(db, cell_id)


@router.get("/cell-sets/{cell_id}/part2/runs/{run_id}/proposal/{plane_key}")
def proposal_mask(
    cell_id: str,
    run_id: str,
    plane_key: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    from annotator_platform.db.models import Job
    from annotator_platform.services.jobs import refresh_job_status

    cell = db.get(CellSet, cell_id)
    job = db.get(Job, run_id)
    if not cell or not job:
        raise HTTPException(404)
    _project_member(db, cell.project_id, user)
    job = part2_runs.follow_cpu_fallback(db, job)
    job = refresh_job_status(db, job)
    path = part2_runs.proposal_path(job, cell_id, plane_key)
    if not path.is_file():
        raise HTTPException(404, "Proposal mask is not ready")
    return Response(path.read_bytes(), media_type=NPY_MEDIA_TYPE)


class ReviewIn(BaseModel):
    plane_key: str = "000"


@router.post("/cell-sets/{cell_id}/part2/runs/{run_id}/accept")
def accept(
    cell_id: str,
    run_id: str,
    body: ReviewIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    cell = db.get(CellSet, cell_id)
    if not cell:
        raise HTTPException(404)
    _project_member(db, cell.project_id, user)
    try:
        return part2_runs.accept_proposal(db, cell_id, run_id, body.plane_key)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/cell-sets/{cell_id}/part2/runs/{run_id}/reject")
def reject(
    cell_id: str,
    run_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    cell = db.get(CellSet, cell_id)
    if not cell:
        raise HTTPException(404)
    _project_member(db, cell.project_id, user)
    try:
        return part2_runs.reject_proposal(db, cell_id, run_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
