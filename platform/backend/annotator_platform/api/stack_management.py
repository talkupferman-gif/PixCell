"""Project stack visibility and reversible removal."""

import json
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import Integer, func, select
from sqlalchemy.orm import Session
from annotator_platform.db.models import Job, Project, ProjectMember, Role, SourceStack, User
from annotator_platform.db.simple_flow import DetectionTile, StackTrash
from annotator_platform.db.session import get_db
from annotator_platform.services.auth import get_current_user
from annotator_platform.services.jobs import refresh_job_status
from annotator_platform.services.locking import stack_lock
from annotator_platform.services.project_delete import hard_delete_project
from .routes import authorize_request

router = APIRouter(dependencies=[Depends(authorize_request)])


def can_manage(db, project_id, user):
    role = db.scalar(
        select(ProjectMember.role).where(
            ProjectMember.project_id == project_id, ProjectMember.user_id == user.id
        )
    )
    return role in (Role.owner, Role.admin)


def project_stack_state(db, project, user):
    records = db.execute(
        select(SourceStack.id, SourceStack.name, StackTrash.trashed_at)
        .join(StackTrash, StackTrash.stack_id == SourceStack.id)
        .where(SourceStack.project_id == project.id)
    ).all()
    progress = db.execute(
        select(
            DetectionTile.stack_id,
            func.count(),
            func.sum(DetectionTile.complete.cast(Integer)),
        )
        .join(SourceStack, SourceStack.id == DetectionTile.stack_id)
        .where(
            SourceStack.project_id == project.id,
            DetectionTile.tile_size == project.detector_tile_size,
            DetectionTile.overlap == project.detector_overlap,
        )
        .group_by(DetectionTile.stack_id)
    ).all()
    manager = can_manage(db, project.id, user)
    role = db.scalar(
        select(ProjectMember.role).where(
            ProjectMember.project_id == project.id, ProjectMember.user_id == user.id
        )
    )
    return dict(
        can_manage_stacks=manager,
        can_delete_project=role == Role.owner,
        trash_ids=[r.id for r in records],
        trash=[dict(id=r.id, name=r.name, at=r.trashed_at) for r in records]
        if manager
        else [],
        box_progress={k: dict(total=n, complete=c) for k, n, c in progress},
    )


class Change(BaseModel):
    target_id: str


def target(db, project_id, ident, user):
    if not can_manage(db, project_id, user):
        raise HTTPException(403, "A project owner or admin is required")
    stack = db.get(SourceStack, ident)
    if not stack or stack.project_id != project_id:
        raise HTTPException(404, "Stack unavailable")
    return stack


def blocking_jobs(db, stack):
    jobs = db.scalars(
        select(Job).where(
            Job.project_id == stack.project_id,
            Job.status.in_(["waiting", "queued", "running"]),
        )
    ).all()
    result = []
    for job in jobs:
        cfg = json.loads(job.config_json)
        # Earlier training/export jobs can omit source IDs. Protect their input while running.
        if cfg.get("action") == "register" or (
            cfg.get("stack_id") and cfg["stack_id"] != stack.id
        ):
            continue
        current = refresh_job_status(db, job)
        if current.status in ("waiting", "queued", "running"):
            result.append(dict(id=current.id, status=current.status, kind=current.kind))
    return result


@router.get("/projects/{project_id}/stack-management/{target_id}/jobs")
def jobs(
    project_id: str,
    target_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return blocking_jobs(db, target(db, project_id, target_id, user))


@router.post("/projects/{project_id}/stack-management/trash")
def trash(
    project_id: str,
    body: Change,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    stack = target(db, project_id, body.target_id, user)
    with stack_lock(stack.id):
        if blocking_jobs(db, stack):
            raise HTTPException(
                409,
                "An active job uses this project data. Check Jobs before moving the stack to trash.",
            )
        if not db.get(StackTrash, stack.id):
            db.add(StackTrash(stack_id=stack.id, trashed_by=user.id))
            db.commit()
    return {"trashed": True}


@router.post("/projects/{project_id}/stack-management/restore")
def restore(
    project_id: str,
    body: Change,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    stack = target(db, project_id, body.target_id, user)
    with stack_lock(stack.id):
        row = db.get(StackTrash, stack.id)
        if row:
            db.delete(row)
            db.commit()
    return {"restored": True}


class DeleteProjectIn(BaseModel):
    confirm_name: str = Field(min_length=1)


@router.delete("/projects/{project_id}")
def delete_project(
    project_id: str,
    body: DeleteProjectIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Hard-delete a project. Owner-only. Quarantines storage artifacts under `_trash/`."""
    role = db.scalar(
        select(ProjectMember.role).where(
            ProjectMember.project_id == project_id, ProjectMember.user_id == user.id
        )
    )
    if role != Role.owner:
        raise HTTPException(403, "Only the project owner can permanently delete a project")
    project = db.get(Project, project_id)
    if not project:
        raise HTTPException(404, "Project not found")
    if body.confirm_name.strip() != project.name:
        raise HTTPException(422, "Type the exact project name to confirm deletion")
    active = db.scalars(
        select(Job).where(
            Job.project_id == project_id,
            Job.status.in_(["waiting", "queued", "running"]),
        )
    ).all()
    blocking = []
    for job in active:
        current = refresh_job_status(db, job)
        if current.status in ("waiting", "queued", "running"):
            blocking.append(dict(id=current.id, status=current.status, kind=current.kind))
    if blocking:
        raise HTTPException(
            409,
            "Active jobs are using this project. Cancel or wait for them on the Jobs page first.",
        )
    return hard_delete_project(db, project)
