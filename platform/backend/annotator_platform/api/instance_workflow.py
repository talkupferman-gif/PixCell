"""HTTP routes for side-project instance proposal runs."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from annotator_platform.api.routes import authorize_request
from annotator_platform.api.schemas import InstanceRunIn
from annotator_platform.api.stack_management import can_manage
from annotator_platform.db.models import Project, ProjectMember, SourceStack, StackPlane, User
from annotator_platform.db.session import get_db
from annotator_platform.services.auth import get_current_user
from annotator_platform.services.instance_runs import (
    find_stack_manifest,
    list_cells,
    overlay_png,
    plane_proposals,
    proposal_mask_png,
    read_status,
    run_dir,
    start_run,
)
from annotator_platform.services.paths import resolve_project_slide_path

router = APIRouter(dependencies=[Depends(authorize_request)])


def _member_project(db: Session, project_id: str, user: User) -> Project:
    project = db.get(Project, project_id)
    if not project:
        raise HTTPException(404)
    member = db.scalar(
        select(ProjectMember.id).where(
            ProjectMember.project_id == project_id, ProjectMember.user_id == user.id
        )
    )
    if member is None:
        raise HTTPException(403, "Project membership required")
    return project


def _stack(db: Session, project: Project, stack_id: str) -> tuple[SourceStack, list[StackPlane]]:
    stack = db.get(SourceStack, stack_id)
    if not stack or stack.project_id != project.id:
        raise HTTPException(404)
    planes = list(
        db.scalars(
            select(StackPlane)
            .where(StackPlane.stack_id == stack.id)
            .order_by(StackPlane.order_index)
        )
    )
    return stack, planes


@router.get("/instance/catalog")
def instance_catalog(user: User = Depends(get_current_user)):
    from annotator_platform.services.instance_runs import _ensure_astroseg

    _ensure_astroseg()
    from astroseg.instance_workflow import catalog

    return catalog()


@router.get("/projects/{project_id}/stacks/{stack_id}/instance-run")
def get_instance_run(
    project_id: str,
    stack_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    project = _member_project(db, project_id, user)
    stack, planes = _stack(db, project, stack_id)
    folder = run_dir(project.id, stack.id)
    payload = list_cells(folder) if read_status(folder).get("status") == "complete" else {
        "status": read_status(folder),
        "cells": [],
        "accepted": False,
    }
    try:
        payload["manifest"] = str(find_stack_manifest(project, planes))
    except HTTPException:
        payload["manifest"] = None
    payload["workflow"] = getattr(project, "workflow", None) or "two_model"
    payload["stack"] = {"id": stack.id, "name": stack.name, "plane_count": len(planes)}
    return payload


@router.post("/projects/{project_id}/stacks/{stack_id}/instance-run")
def start_instance_run(
    project_id: str,
    stack_id: str,
    body: InstanceRunIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    project = _member_project(db, project_id, user)
    if not can_manage(db, project.id, user):
        raise HTTPException(403, "Project owner or admin required")
    if (getattr(project, "workflow", None) or "two_model") != "instance_masks":
        raise HTTPException(409, "This project uses the two-model workflow")
    stack, planes = _stack(db, project, stack_id)
    review = None
    if body.depth_reviewer.strip() and body.depth_evidence.strip():
        review = {
            "reviewer": body.depth_reviewer.strip(),
            "evidence": body.depth_evidence.strip(),
        }
    return start_run(
        project,
        stack,
        planes,
        method=body.method,
        allow_real_tissue=body.allow_real_tissue,
        depth_review=review,
        min_area=body.min_area,
        min_distance=body.min_distance,
        min_iou=body.min_iou,
    )


@router.get("/projects/{project_id}/stacks/{stack_id}/instance-overlay")
def instance_overlay(
    project_id: str,
    stack_id: str,
    plane_index: int = 0,
    proposals: bool = True,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    project = _member_project(db, project_id, user)
    stack, planes = _stack(db, project, stack_id)
    if not planes or plane_index < 0 or plane_index >= len(planes):
        raise HTTPException(400, "plane_index is outside the stack")
    plane = planes[plane_index]
    if not plane.absolute_path:
        raise HTTPException(400, "This plane is missing")
    slide = resolve_project_slide_path(plane.absolute_path, project)
    png = overlay_png(
        run_dir(project.id, stack.id),
        slide,
        plane_index,
        show_proposals=proposals,
    )
    return Response(content=png, media_type="image/png")


@router.get("/projects/{project_id}/stacks/{stack_id}/instance-proposals")
def instance_proposals(
    project_id: str,
    stack_id: str,
    plane_index: int = 0,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    project = _member_project(db, project_id, user)
    stack, planes = _stack(db, project, stack_id)
    if not planes or plane_index < 0 or plane_index >= len(planes):
        raise HTTPException(400, "plane_index is outside the stack")
    return {
        "plane_index": plane_index,
        "accepted": False,
        "cells": plane_proposals(run_dir(project.id, stack.id), plane_index),
    }


@router.get("/projects/{project_id}/stacks/{stack_id}/instance-proposal-mask")
def instance_proposal_mask(
    project_id: str,
    stack_id: str,
    cell_id: str,
    plane_index: int = 0,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    project = _member_project(db, project_id, user)
    stack, _planes = _stack(db, project, stack_id)
    from annotator_platform.services.masks import NPY_MEDIA_TYPE

    payload = proposal_mask_png(run_dir(project.id, stack.id), plane_index, cell_id)
    return Response(content=payload, media_type=NPY_MEDIA_TYPE)
