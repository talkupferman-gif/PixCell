from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Response, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from annotator_platform.services.detector_catalog import DETECTOR_ARCHITECTURES
from annotator_platform.api.schemas import (
    AcceptSuggestionIn,
    BrowseIn,
    LoginIn,
    OpIn,
    PredictJobIn,
    ProjectCreate,
    ProjectDetectorSettings,
    SnapshotIn,
    StackCreate,
    TokenOut,
    TrainJobIn,
    UserCreate,
    WorkRegionCreate,
    WorkRegionUpdate,
)
from annotator_platform.config import get_settings
from annotator_platform.db.models import (
    Job,
    ModelRegistry,
    Project,
    ProjectMember,
    Role,
    Snapshot,
    SourceStack,
    StackPlane,
    SuggestionSet,
    User,
    WorkRegion,
)
from annotator_platform.db.simple_flow import CellSet, DetectionTile, StackTrash
from annotator_platform.db.session import get_db, sync_site_admins
from annotator_platform.services.annotations import (
    apply_operation,
    get_revision,
    list_cells_in_viewport,
)
from annotator_platform.services.auth import (
    GUEST_USERNAME,
    create_token,
    get_current_user,
    hash_password,
    is_site_admin,
    require_user,
)
from annotator_platform.services.job_monitor import monitor_fields
from annotator_platform.services.jobs import (
    ACTIVE_JOB_STATUSES,
    cancel_job,
    create_and_submit_job,
    refresh_job_status,
)
from annotator_platform.services.paths import (
    list_svs_in_folder,
    resolve_project_slide_path,
    resolve_under_permitted,
)
from annotator_platform.services.slides import get_slide_service
from annotator_platform.services.snapshots import create_snapshot


async def authorize_request(request: Request, db: Session = Depends(get_db)):
    if request.url.path in {"/api/auth/login", "/api/auth/ssh-login", "/api/auth/access", "/api/auth/signup", "/api/auth/guest", "/api/health"}:
        return
    from fastapi.security import HTTPBearer

    user = get_current_user(await HTTPBearer()(request), db)
    guest = user.username == GUEST_USERNAME
    route = request.scope.get("route")
    route_path = route.path.removeprefix("/api") if route is not None else ""
    if guest and (request.method != "GET" or route_path not in GUEST_READ_ROUTES):
        raise HTTPException(403, "Guest access is read-only. Create an account to make changes.")
    site_admin = is_site_admin(user)
    if (request.method, route_path) in GLOBAL_ADMIN_ROUTES and not site_admin:
        raise HTTPException(403, "Administrator required")
    projects = set()
    stacks = set()
    body = None
    identifiers = dict(request.path_params)
    if request.method in {"POST", "PATCH", "PUT"}:
        try:
            body = await request.json()
        except (ValueError, UnicodeError):
            body = None
        if isinstance(body, dict):
            for key in ("project_id", "stack_id", "job_id", "snapshot_id", "model_id", "plane_id", "suggestion_set_id"):
                value = body.get(key)
                if isinstance(value, str):
                    if key in identifiers and identifiers[key] != value:
                        raise HTTPException(422, "Request identifiers disagree")
                    identifiers.setdefault(key, value)
    if identifiers.get("project_id"):
        projects.add(identifiers["project_id"])
    for key, model in [
        ("stack_id", SourceStack),
        ("job_id", Job),
        ("snapshot_id", Snapshot),
        ("model_id", ModelRegistry),
    ]:
        if identifiers.get(key):
            record = db.get(model, identifiers[key])
            if not record:
                raise HTTPException(404)
            if record.project_id:
                projects.add(record.project_id)
    if identifiers.get("plane_id"):
        plane = db.get(StackPlane, identifiers["plane_id"])
        if not plane:
            raise HTTPException(404)
        projects.add(db.get(SourceStack, plane.stack_id).project_id)
    if identifiers.get("suggestion_set_id"):
        suggestion = db.get(SuggestionSet, identifiers["suggestion_set_id"])
        if not suggestion:
            raise HTTPException(404)
        projects.add(db.get(SourceStack, suggestion.stack_id).project_id)
    if identifiers.get("region_id"):
        region = db.get(WorkRegion, identifiers["region_id"])
        if not region:
            raise HTTPException(404)
        projects.add(db.get(SourceStack, region.stack_id).project_id)
    if identifiers.get("tile_id"):
        tile = db.get(DetectionTile, identifiers["tile_id"])
        if not tile:
            raise HTTPException(404)
        projects.add(db.get(SourceStack, tile.stack_id).project_id)
    # Other routes (e.g. model suggestions) use cell_id for identifiers that are not cell sets.
    cell = None
    if identifiers.get("cell_id") and route_path.startswith("/cell-sets/"):
        cell = db.get(CellSet, identifiers["cell_id"])
        if not cell:
            raise HTTPException(404)
        projects.add(cell.project_id)
    if identifiers.get("stack_id"):
        stacks.add(identifiers["stack_id"])
    for key, model in (("plane_id", StackPlane), ("tile_id", DetectionTile), ("region_id", WorkRegion), ("suggestion_set_id", SuggestionSet)):
        if identifiers.get(key):
            stacks.add(db.get(model, identifiers[key]).stack_id)
    if cell is not None:
        stacks.add(cell.source_stack_id)
    if isinstance(body, dict):
        for key, model, column in (("tile_ids", DetectionTile, DetectionTile.stack_id), ("cell_ids", CellSet, CellSet.source_stack_id)):
            ids = body.get(key)
            if isinstance(ids, list) and all(isinstance(i,str) for i in ids) and ids:
                stacks.update(db.scalars(select(column).where(model.id.in_(ids))))
        ids = body.get("stack_ids")
        if isinstance(ids,list):
            stacks.update(i for i in ids if isinstance(i,str))
    if stacks and db.scalar(select(StackTrash.stack_id).where(StackTrash.stack_id.in_(stacks)).limit(1)):
        raise HTTPException(410, "This stack is in Trash. A project owner or admin can restore it.")
    if guest and any(p != get_settings().auth.self_service_project_id for p in projects):
        raise HTTPException(403, "This project is unavailable to guests")
    roles = {}
    for project in projects:
        member = db.scalar(
            select(ProjectMember).where(
                ProjectMember.project_id == project, ProjectMember.user_id == user.id
            )
        )
        if not member:
            raise HTTPException(403, "Project membership required")
        roles[project] = member.role
    if (request.method, route_path) in MANAGER_ROUTES and not site_admin:
        if not roles or any(r not in (Role.owner, Role.admin) for r in roles.values()):
            raise HTTPException(403, "A project owner or admin is required")

    if request.method in {"PUT", "PATCH", "POST", "DELETE"} and not route_path.endswith("/versions") and "/versions/" not in route_path:
        from annotator_platform.services.stack_history import track
        from starlette.concurrency import run_in_threadpool

        await run_in_threadpool(track, db, user.id)

    
GUEST_READ_ROUTES = {
    "/auth/me", "/projects", "/projects/{project_id}",
    "/stacks/{stack_id}", "/planes/{plane_id}/info", "/planes/{plane_id}/tile",
    "/planes/{plane_id}/pyramid/{level}/{column}/{row}",
    "/stacks/{stack_id}/planes/{plane_id}/detection-tiles", "/detection-tiles/{tile_id}",
    "/detection-tiles/{tile_id}/image", "/projects/{project_id}/cell-sets",
    "/cell-sets/{cell_id}", "/cell-sets/{cell_id}/image/{plane_key}",
    "/cell-sets/{cell_id}/mask/{plane_key}",
}

# Server-wide actions: browsing cluster folders, creating projects and accounts.
GLOBAL_ADMIN_ROUTES = {
    ("POST", "/auth/users"),
    ("POST", "/files/browse"),
    ("GET", "/files/preview"),
    ("POST", "/projects"),
    ("GET", "/lif/import-roots"),
    ("POST", "/lif/browse"),
    ("POST", "/projects/lif"),
}

# Project settings, server data imports, datasets and GPU/CPU jobs. Editors only annotate.
MANAGER_ROUTES = {
    ("PATCH", "/projects/{project_id}/detector-settings"),
    ("POST", "/projects/{project_id}/stacks"),
    ("POST", "/projects/{project_id}/lif-import"),
    ("POST", "/projects/{project_id}/stacks/{stack_id}/instance-run"),
    ("POST", "/projects/{project_id}/jobs/train"),
    ("POST", "/projects/{project_id}/jobs/predict"),
    ("POST", "/jobs/{job_id}/cancel"),
    ("POST", "/projects/{project_id}/box-detectors/train"),
    ("POST", "/projects/{project_id}/part1/train"),
    ("POST", "/part1/train/{train_id}/save"),
    ("POST", "/part1/train/{train_id}/discard"),
    ("POST", "/projects/{project_id}/part2/train"),
    ("POST", "/part2/train/{train_id}/save"),
    ("POST", "/part2/train/{train_id}/discard"),
    ("POST", "/stacks/{stack_id}/part1/runs"),
    ("DELETE", "/part1/runs/{run_id}"),
    ("POST", "/stacks/{stack_id}/part1/runs/{run_id}/commit"),
    # Global Part-1 model delete is app-scoped (model.project_id is often NULL), so it
    # must not require a project owner role — any authenticated non-guest may delete.
    ("POST", "/detection-tiles/{tile_id}/detector-runs"),
    ("POST", "/detection-tiles/{tile_id}/detector-runs/{job_id}/retry"),
    # Stack-wide changes to every tile of a run. Tile-level commit and delete stay open to editors.
    ("POST", "/stacks/{stack_id}/detector-runs/{job_id}/commit"),
    ("POST", "/stacks/{stack_id}/detector-runs/{job_id}/discard"),
    ("POST", "/stacks/{stack_id}/detector-runs/{job_id}/undo-commit"),
    ("DELETE", "/stacks/{stack_id}/detector-runs/{job_id}"),
    ("DELETE", "/projects/{project_id}/box-detectors/{model_id}"),
    ("DELETE", "/projects/{project_id}"),
    ("POST", "/projects/{project_id}/cascade/datasets"),
    ("POST", "/projects/{project_id}/cascade/jobs"),
    ("POST", "/projects/{project_id}/datasets/prepare"),
    ("POST", "/projects/{project_id}/jobs/pseudo-labels"),
    ("POST", "/projects/{project_id}/datasets/guided"),
    ("POST", "/projects/{project_id}/cell-sets/import"),
    ("POST", "/projects/{project_id}/jobs/train-detector"),
    ("POST", "/projects/{project_id}/jobs/train-segmenter"),
}

router = APIRouter(dependencies=[Depends(authorize_request)])


def self_service_project(db):
    ident = get_settings().auth.self_service_project_id
    return db.get(Project, ident) if ident else None


@router.get("/auth/access")
def access_options(db: Session = Depends(get_db)):
    return {"self_service": self_service_project(db) is not None}


class SignupIn(BaseModel):
    username: str = Field(min_length=3, max_length=64, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]+$")
    password: str = Field(min_length=12, max_length=128)


@router.post("/auth/signup", response_model=TokenOut, status_code=201)
def signup(body: SignupIn, db: Session = Depends(get_db)):
    project = self_service_project(db)
    if not project:
        raise HTTPException(404, "Sign-up is unavailable")
    username = body.username.lower()
    if username == GUEST_USERNAME or db.scalar(select(User.id).where(func.lower(User.username) == username)):
        raise HTTPException(409, "That username is taken")
    user = User(username=username, display_name=body.username, password_hash=hash_password(body.password))
    db.add(user)
    try:
        db.flush()
        db.add(ProjectMember(project_id=project.id, user_id=user.id, role=Role.editor))
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "That username is taken") from exc
    return TokenOut(access_token=create_token(user),username=user.username,user_id=user.id)


@router.post("/auth/guest", response_model=TokenOut)
def guest_session(db: Session = Depends(get_db)):
    from annotator_platform.services.locking import stack_lock

    project = self_service_project(db)
    if not project:
        raise HTTPException(404, "Guest access is unavailable")
    with stack_lock("guest-account"):
        guest = db.scalar(select(User).where(User.username == GUEST_USERNAME))
        if guest is None:
            guest = User(username=GUEST_USERNAME, display_name="Guest", password_hash="disabled")
            db.add(guest)
            db.flush()
        if not db.scalar(select(ProjectMember.id).where(ProjectMember.project_id==project.id,ProjectMember.user_id==guest.id)):
            db.add(ProjectMember(project_id=project.id,user_id=guest.id,role=Role.editor))
        db.commit()
    return TokenOut(access_token=create_token(guest),username=guest.username,user_id=guest.id)


@router.get("/health")
def health(db: Session = Depends(get_db)):
    import os
    from sqlalchemy import text

    db.execute(text("SELECT 1"))
    return {"ok": True, "service": get_settings().app.name,
            "release": Path(os.environ["PIXCELL_RELEASE_ROOT"]).name
            if "PIXCELL_RELEASE_ROOT" in os.environ else None}


@router.post("/auth/login", response_model=TokenOut)
def login(body: LoginIn, db: Session = Depends(get_db)):
    username = body.username if db.scalar(select(User.id).where(User.username == body.username)) else body.username.lower()
    user = require_user(db, username, body.password)
    return TokenOut(
        access_token=create_token(user), username=user.username, user_id=user.id
    )


class SshLoginIn(BaseModel):
    code: str = Field(min_length=43, max_length=43)


@router.post("/auth/ssh-login", response_model=TokenOut)
def ssh_login(body: SshLoginIn, response: Response, db: Session = Depends(get_db)):
    from annotator_platform.services.ssh_login import redeem

    user_id = redeem(body.code)
    user = db.get(User, user_id) if user_id else None
    if not user or not user.is_active:
        raise HTTPException(401, "This SSH sign-in link has expired or was already used.")
    response.headers["Cache-Control"] = "no-store"
    return TokenOut(
        access_token=create_token(user), username=user.username, user_id=user.id
    )


@router.post("/auth/users")
def create_user(
    body: UserCreate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if db.scalar(select(User).where(User.username == body.username)):
        raise HTTPException(400, "Username taken")
    u = User(
        username=body.username,
        display_name=body.display_name or body.username,
        password_hash=hash_password(body.password),
    )
    db.add(u)
    db.commit()
    sync_site_admins(db)
    return {"id": u.id, "username": u.username}


@router.get("/auth/me")
def me(user: User = Depends(get_current_user)):
    return {"id": user.id, "username": user.username, "display_name": user.display_name}


@router.post("/files/browse")
def browse(body: BrowseIn, user: User = Depends(get_current_user)):
    folder = resolve_under_permitted(body.path)
    if not folder.is_dir():
        raise HTTPException(400, "Not a directory")
    entries = []
    for p in sorted(folder.iterdir()):
        if p.name.startswith("."):
            continue
        item = {"name": p.name, "path": str(p), "is_dir": p.is_dir()}
        if p.is_file():
            item["is_svs"] = p.suffix.lower() in {".svs", ".tif", ".tiff", ".ndpi"}
        entries.append(item)
    svs = [{"name": f.name, "path": str(f)} for f in list_svs_in_folder(folder)]
    return {"path": str(folder), "entries": entries, "svs_files": svs}


@router.get("/files/preview")
def preview_svs(path: str, user: User = Depends(get_current_user)):
    p = resolve_under_permitted(path)
    if not p.is_file():
        raise HTTPException(404, "File not found")
    info = get_slide_service().info(p)
    thumb = get_slide_service().thumbnail(p)
    import base64

    return {
        "info": info.__dict__,
        "thumbnail_jpeg_base64": base64.b64encode(thumb).decode("ascii"),
    }


@router.get("/projects")
def list_projects(
    db: Session = Depends(get_db), user: User = Depends(get_current_user)
):
    stack_count = (select(func.count(SourceStack.id)).where(SourceStack.project_id == Project.id,
                   SourceStack.id.not_in(select(StackTrash.stack_id))).scalar_subquery())
    projects = db.execute(
        select(Project, stack_count)
        .join(ProjectMember, ProjectMember.project_id == Project.id)
        .where(ProjectMember.user_id == user.id)
        .order_by(Project.updated_at.desc())
    ).all()
    out = []
    for p, count in projects:
        if user.username == GUEST_USERNAME and p.id != get_settings().auth.self_service_project_id:
            continue
        out.append(
            {
                "id": p.id,
                "name": p.name,
                "description": p.description,
                "source_folder": p.source_folder,
                "donor_id": p.donor_id,
                "specimen_id": p.specimen_id,
                "stain": p.stain,
                "updated_at": p.updated_at.isoformat(),
                "stack_count": count,
                "workflow": getattr(p, "workflow", None) or "two_model",
            }
        )
    return out


@router.post("/projects")
def create_project(
    body: ProjectCreate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    folder = resolve_under_permitted(body.source_folder)
    if not folder.is_dir():
        raise HTTPException(400, "source_folder must be a directory")
    tile_size = int(body.detector_tile_size)
    overlap = int(body.detector_overlap)
    if tile_size < 256 or tile_size > 8192:
        raise HTTPException(422, "detector_tile_size must be 256..8192")
    if overlap < 0 or overlap >= tile_size:
        raise HTTPException(422, "detector_overlap must be >= 0 and < tile size")
    workflow = body.workflow if body.workflow in {"two_model", "instance_masks"} else None
    if workflow is None:
        raise HTTPException(422, "workflow must be two_model or instance_masks")
    project = Project(
        name=body.name,
        description=body.description,
        source_folder=str(folder),
        donor_id=body.donor_id,
        specimen_id=body.specimen_id,
        stain=body.stain,
        detector_tile_size=tile_size,
        detector_overlap=overlap,
        workflow=workflow,
    )
    db.add(project)
    db.flush()
    db.add(ProjectMember(project_id=project.id, user_id=user.id, role=Role.owner))
    # Thumbnail from first SVS if present
    files = list_svs_in_folder(folder)
    if files:
        thumb_bytes = get_slide_service().thumbnail(files[0])
        thumb_path = (
            get_settings().storage_path("tiles") / f"project_{project.id}_thumb.jpg"
        )
        thumb_path.write_bytes(thumb_bytes)
        project.thumbnail_path = str(thumb_path)
    db.commit()
    sync_site_admins(db)
    db.refresh(project)
    return {"id": project.id, "name": project.name}


@router.get("/projects/{project_id}")
def get_project(
    project_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    p = db.get(Project, project_id)
    if not p:
        raise HTTPException(404)
    from .stack_management import project_stack_state
    state = project_stack_state(db,p,user)
    plane_counts = select(func.count(StackPlane.id)).where(StackPlane.stack_id == SourceStack.id).scalar_subquery()
    region_counts = select(func.count(WorkRegion.id)).where(WorkRegion.stack_id == SourceStack.id).scalar_subquery()
    stacks = db.execute(select(SourceStack, plane_counts, region_counts).where(SourceStack.project_id == p.id))
    return {
        **state,
        "id": p.id,
        "name": p.name,
        "description": p.description,
        "source_folder": p.source_folder,
        "donor_id": p.donor_id,
        "specimen_id": p.specimen_id,
        "stain": p.stain,
        "detector_tile_size": getattr(p, "detector_tile_size", None) or 4096,
        "detector_overlap": getattr(p, "detector_overlap", None) or 512,
        "workflow": getattr(p, "workflow", None) or "two_model",
        "stacks": [
            {
                "id": s.id,
                "name": s.name,
                "plane_count": planes,
                "work_region_count": regions,
                "pixel_size_x_um": s.pixel_size_x_um,
                "pixel_size_y_um": s.pixel_size_y_um,
            }
            for s, planes, regions in stacks if s.id not in state["trash_ids"]
        ],
    }


@router.patch("/projects/{project_id}/detector-settings")
def update_project_detector_settings(
    project_id: str,
    body: ProjectDetectorSettings,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Update Model-1 tile grid settings (project-level; not changed from the tiles page)."""
    p = db.get(Project, project_id)
    if not p:
        raise HTTPException(404)
    if body.detector_overlap >= body.detector_tile_size:
        raise HTTPException(422, "detector_overlap must be < detector_tile_size")
    p.detector_tile_size = int(body.detector_tile_size)
    p.detector_overlap = int(body.detector_overlap)
    p.updated_at = datetime.utcnow()
    db.commit()
    return {
        "id": p.id,
        "detector_tile_size": p.detector_tile_size,
        "detector_overlap": p.detector_overlap,
    }


@router.post("/projects/{project_id}/stacks")
def create_stack(
    project_id: str,
    body: StackCreate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    project = db.get(Project, project_id)
    if not project:
        raise HTTPException(404)
    folder = Path(project.source_folder)
    stack = SourceStack(
        project_id=project_id,
        name=body.name,
        pixel_size_x_um=body.pixel_size_x_um,
        pixel_size_y_um=body.pixel_size_y_um,
        notes=body.notes,
    )
    db.add(stack)
    db.flush()
    for plane in body.planes:
        abs_path = None
        width = height = levels = 0
        if not plane.missing and plane.filename:
            abs_path = str((folder / plane.filename).resolve())
            resolve_project_slide_path(abs_path, project)
            info = get_slide_service().info(Path(abs_path))
            width, height, levels = info.width, info.height, info.levels
            if body.pixel_size_x_um == 0.25 and info.mpp_x:
                stack.pixel_size_x_um = info.mpp_x
            if body.pixel_size_y_um == 0.25 and info.mpp_y:
                stack.pixel_size_y_um = info.mpp_y
        db.add(
            StackPlane(
                stack_id=stack.id,
                order_index=plane.order_index,
                z_um=plane.z_um,
                filename=plane.filename,
                absolute_path=abs_path,
                missing=plane.missing,
                width=width,
                height=height,
                levels=levels,
            )
        )
    project.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(stack)
    return {"id": stack.id, "name": stack.name}


@router.get("/stacks/{stack_id}")
def get_stack(
    stack_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)
):
    stack = db.get(SourceStack, stack_id)
    if not stack:
        raise HTTPException(404)
    project = db.get(Project, stack.project_id)
    return {
        "id": stack.id,
        "project_id": stack.project_id,
        "name": stack.name,
        "pixel_size_x_um": stack.pixel_size_x_um,
        "pixel_size_y_um": stack.pixel_size_y_um,
        "notes": stack.notes,
        "detector_tile_size": (getattr(project, "detector_tile_size", None) or 4096)
        if project
        else 4096,
        "detector_overlap": (getattr(project, "detector_overlap", None) or 512)
        if project
        else 512,
        "revision": get_revision(db, stack.id),
        "planes": [
            {
                "id": p.id,
                "order_index": p.order_index,
                "z_um": p.z_um,
                "filename": p.filename,
                "missing": p.missing,
                "width": p.width,
                "height": p.height,
                "levels": p.levels,
            }
            for p in stack.planes
        ],
        "work_regions": [
            {
                "id": w.id,
                "name": w.name,
                "x": w.x,
                "y": w.y,
                "width": w.width,
                "height": w.height,
                "plane_ids": json.loads(w.plane_ids_json),
                "completion_score": w.completion_score,
                "notes": w.notes,
            }
            for w in stack.work_regions
        ],
    }


@router.get("/planes/{plane_id}/tile")
def get_tile(
    plane_id: str,
    level: int = 0,
    x: int = 0,
    y: int = 0,
    width: int = 256,
    height: int = 256,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if width > 2048 or height > 2048 or width < 1 or height < 1:
        raise HTTPException(400, "Invalid tile size")
    plane = db.get(StackPlane, plane_id)
    if not plane or plane.missing or not plane.absolute_path:
        raise HTTPException(404, "Plane unavailable")
    data = get_slide_service().read_tile(
        Path(plane.absolute_path), level, x, y, width, height
    )
    return Response(content=data, media_type="image/jpeg")


@router.get("/planes/{plane_id}/info")
def plane_info(
    plane_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)
):
    plane = db.get(StackPlane, plane_id)
    if not plane or plane.missing or not plane.absolute_path:
        raise HTTPException(404)
    info = get_slide_service().info(Path(plane.absolute_path))
    return info.__dict__


@router.post("/stacks/{stack_id}/work-regions")
def create_work_region(
    stack_id: str,
    body: WorkRegionCreate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    stack = db.get(SourceStack, stack_id)
    if not stack:
        raise HTTPException(404)
    if body.width <= 0 or body.height <= 0:
        raise HTTPException(400, "Invalid region size")
    wr = WorkRegion(
        stack_id=stack_id,
        name=body.name,
        notes=body.notes,
        x=body.x,
        y=body.y,
        width=body.width,
        height=body.height,
        plane_ids_json=json.dumps(body.plane_ids),
        completion_score=max(1, min(10, body.completion_score)),
    )
    db.add(wr)
    db.commit()
    db.refresh(wr)
    return {"id": wr.id}


@router.patch("/work-regions/{region_id}")
def update_work_region(
    region_id: str,
    body: WorkRegionUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    wr = db.get(WorkRegion, region_id)
    if not wr:
        raise HTTPException(404)
    data = body.model_dump(exclude_unset=True)
    if "plane_ids" in data:
        wr.plane_ids_json = json.dumps(data.pop("plane_ids"))
    for k, v in data.items():
        setattr(wr, k, v)
    wr.updated_at = datetime.utcnow()
    db.commit()
    return {"id": wr.id}


@router.delete("/work-regions/{region_id}")
def delete_work_region(
    region_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    wr = db.get(WorkRegion, region_id)
    if not wr:
        raise HTTPException(404)
    # Deleting a view must not delete cells
    db.delete(wr)
    db.commit()
    return {"ok": True}


@router.get("/stacks/{stack_id}/annotations")
def get_annotations(
    stack_id: str,
    plane_id: str,
    x: float = 0,
    y: float = 0,
    width: float = 1e9,
    height: float = 1e9,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return {
        "revision": get_revision(db, stack_id),
        "cells": list_cells_in_viewport(db, stack_id, plane_id, x, y, width, height),
        "coverage": _coverage_in_view(db, stack_id, plane_id, x, y, width, height),
    }


def _coverage_in_view(db, stack_id, plane_id, x, y, width, height):
    from annotator_platform.db.models import CoverageRegion
    from sqlalchemy import or_

    regions = db.scalars(
        select(CoverageRegion).where(
            CoverageRegion.stack_id == stack_id,
            or_(CoverageRegion.plane_id == plane_id, CoverageRegion.plane_id.is_(None)),
            CoverageRegion.x < x + width,
            CoverageRegion.y < y + height,
            CoverageRegion.x + CoverageRegion.width > x,
            CoverageRegion.y + CoverageRegion.height > y,
        )
    ).all()
    return [
        {
            key: getattr(region, key)
            for key in ("id", "plane_id", "kind", "x", "y", "width", "height")
        }
        for region in regions
    ]


@router.get("/masks/file")
def get_mask_file(
    path: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)
):
    # Only serve from storage root
    settings = get_settings()
    p = Path(path).resolve()
    try:
        p.relative_to(settings.storage_path("masks").parent)
    except ValueError as exc:
        raise HTTPException(403) from exc
    relative = p.relative_to(settings.storage_path("masks").parent)
    if (
        len(relative.parts) < 4
        or relative.parts[0] != "masks"
        or p.suffix.lower() != ".npy"
    ):
        raise HTTPException(403)
    stack = db.get(SourceStack, relative.parts[1])
    if not stack or not db.scalar(
        select(ProjectMember).where(
            ProjectMember.project_id == stack.project_id,
            ProjectMember.user_id == user.id,
        )
    ):
        raise HTTPException(403)
    if not p.is_file():
        raise HTTPException(404)
    return FileResponse(p, media_type="application/x-npy")


@router.post("/stacks/{stack_id}/ops")
async def post_op(
    stack_id: str,
    body: OpIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if not db.get(SourceStack, stack_id):
        raise HTTPException(404)
    result = apply_operation(
        db,
        stack_id=stack_id,
        user_id=user.id,
        client_op_id=body.client_op_id,
        base_revision=body.base_revision,
        op_type=body.op_type,
        payload=body.payload,
    )

    if result["status"] == "applied":
        from .ws import _broadcast

        await _broadcast(
            stack_id,
            {"type": "op_applied", "revision": result["result_revision"]},
            None,
        )
    return result


@router.post("/snapshots")
def post_snapshot(
    body: SnapshotIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    stack = db.get(SourceStack, body.stack_id)
    if not stack:
        raise HTTPException(404)
    snap = create_snapshot(
        db,
        project_id=stack.project_id,
        stack_id=body.stack_id,
        name=body.name,
        notes=body.notes,
        user_id=user.id,
    )
    return {"id": snap.id, "path": snap.path, "revision": snap.revision}


@router.get("/projects/{project_id}/snapshots")
def list_snapshots(
    project_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    rows = db.scalars(
        select(Snapshot)
        .where(Snapshot.project_id == project_id)
        .order_by(Snapshot.created_at.desc())
    ).all()
    return [
        {
            "id": s.id,
            "name": s.name,
            "revision": s.revision,
            "stack_id": s.stack_id,
            "path": s.path,
            "created_at": s.created_at.isoformat(),
        }
        for s in rows
    ]


@router.post("/projects/{project_id}/jobs/train")
def train_job(
    project_id: str,
    body: TrainJobIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    snap = db.get(Snapshot, body.snapshot_id)
    if not snap or snap.project_id != project_id:
        raise HTTPException(404, "Snapshot not found")
    settings = get_settings()
    if body.resources and settings.scheduler.adapter == "slurm":
        raise HTTPException(422, "Slurm job resources are configured by the lab administrator")
    config = body.model_dump()
    config["snapshot_path"] = snap.path
    config["astroseg_path"] = settings.astroseg.package_path
    if not body.dataset_json:
        raise HTTPException(
            422,
            "Prepare a donor-split AstroSeg dataset_json first; this endpoint does not manufacture a training dataset",
        )
    dataset = Path(body.dataset_json).resolve()
    if not settings.is_scientific_path(dataset):
        raise HTTPException(403, "Dataset must be in application storage")
    if not dataset.is_file():
        raise HTTPException(422, "Dataset does not exist")
    config["dataset_json"] = str(dataset)
    if body.semi_supervised not in {None, "consistency", "pseudo_label", "both"}:
        raise HTTPException(422, "Unknown training mode")
    if body.semi_supervised:
        if not body.unlabeled_dataset:
            raise HTTPException(422, "Choose an unlabeled training dataset")
        path = Path(body.unlabeled_dataset).resolve()
        if not settings.is_scientific_path(path) or not path.is_file():
            raise HTTPException(422, "Unlabeled dataset must exist in storage")
    if body.init_from_model_id:
        parent = db.get(ModelRegistry, body.init_from_model_id)
        if not parent or parent.project_id != project_id:
            raise HTTPException(403, "Starting model must belong to this project")
        if parent.architecture in DETECTOR_ARCHITECTURES:
            raise HTTPException(422, "Train box detectors from the detector training page")
        config["init_from"] = parent.checkpoint_path
    # Worker script lives in package
    worker = Path(__file__).resolve().parents[1] / "workers" / "train_worker.py"
    job = create_and_submit_job(
        db,
        project_id=project_id,
        kind="train",
        config=config,
        user_id=user.id,
        command=["python", str(worker), "--job-dir", ".", "--config", "config.json"],
        resources=body.resources,
    )
    return {"id": job.id, "status": job.status.value, "scheduler_id": job.scheduler_id}


@router.post("/projects/{project_id}/jobs/predict")
def predict_job(
    project_id: str,
    body: PredictJobIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    model = db.get(ModelRegistry, body.model_id)
    if not model:
        raise HTTPException(404, "Model not found")
    if model.architecture in DETECTOR_ARCHITECTURES:
        raise HTTPException(422, "Run a box detector from a detection tile")
    worker = Path(__file__).resolve().parents[1] / "workers" / "predict_worker.py"
    config = body.model_dump()
    config["checkpoint_path"] = model.checkpoint_path
    settings = get_settings()
    if body.resources and settings.scheduler.adapter == "slurm":
        raise HTTPException(422, "Slurm job resources are configured by the lab administrator")
    config["astroseg_path"] = settings.astroseg.package_path
    if not body.manifest_json:
        raise HTTPException(422, "A reviewed AstroSeg manifest_json is required")
    manifest = Path(body.manifest_json).resolve()
    if not settings.is_scientific_path(manifest):
        raise HTTPException(403, "Manifest must be in application storage")
    if not manifest.is_file():
        raise HTTPException(422, "Manifest does not exist")
    if body.scope not in {"stack", "work_regions"}:
        raise HTTPException(422, "Submit one explicit stack per job")
    if body.scope == "work_regions":
        if not body.work_region_ids:
            raise HTTPException(422, "Select at least one work region")
        planes = db.scalars(
            select(StackPlane)
            .where(StackPlane.stack_id == body.stack_id)
            .order_by(StackPlane.order_index)
        ).all()
        indices = {p.id: i for i, p in enumerate(planes)}
        regions = []
        for identity in body.work_region_ids:
            region = db.get(WorkRegion, identity)
            if not region or region.stack_id != body.stack_id:
                raise HTTPException(422, "Invalid work region")
            regions.append(
                {
                    "id": region.id,
                    "x": region.x,
                    "y": region.y,
                    "width": region.width,
                    "height": region.height,
                    "plane_indices": [
                        indices[p] for p in json.loads(region.plane_ids_json)
                    ],
                }
            )
        config["regions"] = regions
    job = create_and_submit_job(
        db,
        project_id=project_id,
        kind="predict",
        config=config,
        user_id=user.id,
        command=["python", str(worker), "--job-dir", ".", "--config", "config.json"],
        resources=body.resources,
    )
    return {"id": job.id, "status": job.status.value}


@router.get("/projects/{project_id}/jobs")
def list_jobs(
    project_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    rows = db.scalars(
        select(Job).where(Job.project_id == project_id).order_by(Job.created_at.desc())
    ).all()
    out = []
    for j in rows:
        refresh_job_status(db, j)
        row = {
            "id": j.id,
            "kind": j.kind,
            "status": j.status.value,
            "scheduler_id": j.scheduler_id,
            "detector_family": json.loads(j.config_json).get("family"),
            "progress": j.progress,
            "output_path": j.output_path,
            "error_message": j.error_message,
            "created_at": j.created_at.isoformat(),
            "updated_at": j.updated_at.isoformat(),
        }
        row.update(monitor_fields(db, j, refresh=False))
        if row.get("progress_detail", {}).get("fraction") is not None:
            row["progress"] = row["progress_detail"]["fraction"]
        out.append(row)
    return out


@router.get("/jobs/{job_id}")
def get_job(
    job_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)
):
    job = db.get(Job, job_id)
    if not job:
        raise HTTPException(404)
    refresh_job_status(db, job)
    payload = {
        "id": job.id,
        "kind": job.kind,
        "status": job.status.value,
        "scheduler_id": job.scheduler_id,
        "progress": job.progress,
        "error_message": job.error_message,
        "error": job.error_message,
    }
    payload.update(monitor_fields(db, job, refresh=False))
    if payload.get("progress_detail", {}).get("fraction") is not None:
        payload["progress"] = payload["progress_detail"]["fraction"]
    return payload


@router.post("/jobs/{job_id}/cancel")
def job_cancel(
    job_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)
):
    job = db.get(Job, job_id)
    if not job:
        raise HTTPException(404)
    refresh_job_status(db, job)
    if job.status not in ACTIVE_JOB_STATUSES:
        raise HTTPException(409, f"This job has already {job.status.value}")
    cancel_job(db, job)
    return {"id": job.id, "status": job.status.value}


@router.get("/projects/{project_id}/models")
def list_models(
    project_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    rows = db.scalars(
        select(ModelRegistry).where(ModelRegistry.project_id == project_id)
    ).all()
    return [
        {
            "id": m.id,
            "name": m.name,
            "architecture": m.architecture,
            "checkpoint_format": m.checkpoint_format,
            "parent_model_id": m.parent_model_id,
            "snapshot_id": m.snapshot_id,
            "checkpoint_path": m.checkpoint_path,
            "metrics": json.loads(m.metrics_json),
        }
        for m in rows
    ]


@router.post("/suggestions/accept")
def accept_suggestions(
    body: AcceptSuggestionIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Accept model suggestions into human annotation layer (explicit grade)."""
    sset = db.get(SuggestionSet, body.suggestion_set_id)
    if not sset:
        raise HTTPException(404)
    # Suggestions stored as JSON list of cell polygons for Stage 4 smoke path
    path = Path(sset.path)
    if path.is_dir():
        import zarr
        from annotator_platform.db.models import Cell, CellPlaneMask
        from annotator_platform.services.masks import save_mask_npy, mask_storage_path
        from annotator_platform.services.colors import color_for_stable_id

        root = zarr.open_group(str(path), mode="r")
        if not root.attrs.get("complete"):
            raise HTTPException(422, "Prediction store incomplete")
        planes = db.scalars(
            select(StackPlane)
            .where(StackPlane.stack_id == sset.stack_id)
            .order_by(StackPlane.order_index)
        ).all()
        accepted = []
        from annotator_platform.services.locking import stack_lock
        from annotator_platform.services.annotations import bump_revision

        with stack_lock(sset.stack_id):
            for key in root["cells"].group_keys():
                group = root["cells"][key]
                sid = str(group.attrs["cell_id"])
                if sid not in body.cell_ids:
                    continue
                stable = "suggestion-" + sset.id + "-" + sid
                if db.scalar(
                    select(Cell).where(
                        Cell.stack_id == sset.stack_id, Cell.stable_id == stable
                    )
                ):
                    continue
                cell = Cell(
                    stack_id=sset.stack_id,
                    stable_id=stable,
                    grade=body.grade,
                    color=color_for_stable_id(stable),
                    origin="accepted_suggestion",
                    review_status="accepted",
                    model_confidence=group.attrs.get("confidence"),
                    truncated=group.attrs.get("truncated", False),
                )
                db.add(cell)
                db.flush()
                z0, y, x = group.attrs["bbox_zyx"]
                if group["mask"].shape[1] * group["mask"].shape[2] > 4_000_000:
                    raise HTTPException(
                        422,
                        "Suggestion exceeds editable mask budget; subdivide before acceptance",
                    )
                for z in range(group["mask"].shape[0]):
                    mask = group["mask"][z]
                    if not mask.any():
                        continue
                    dest = mask_storage_path(sset.stack_id, cell.id, planes[z0 + z].id)
                    save_mask_npy(mask, dest)
                    db.add(
                        CellPlaneMask(
                            cell_id=cell.id,
                            plane_id=planes[z0 + z].id,
                            x=x,
                            y=y,
                            width=mask.shape[1],
                            height=mask.shape[0],
                            mask_path=str(dest),
                            provenance="accepted_suggestion",
                        )
                    )
                bump_revision(db, sset.stack_id)
                accepted.append(cell.id)
            db.commit()
        return {"accepted": accepted}
    if not path.is_file():
        raise HTTPException(404, "Suggestion file missing")
    data = json.loads(path.read_text(encoding="utf-8"))
    accepted = []
    for cell in data.get("cells", []):
        if cell.get("id") not in body.cell_ids:
            continue
        result = apply_operation(
            db,
            stack_id=sset.stack_id,
            user_id=user.id,
            client_op_id=f"accept-{sset.id}-{cell['id']}-{user.id}",
            base_revision=get_revision(db, sset.stack_id),
            op_type="draw_new",
            payload={
                "plane_id": cell["plane_id"],
                "points": cell["points"],
                "grade": body.grade,
                "stable_id": cell.get("stable_id") or cell["id"],
            },
        )
        # Mark origin
        if result.get("status") == "applied" and result.get("result", {}).get(
            "cell_id"
        ):
            from annotator_platform.db.models import Cell

            c = db.get(Cell, result["result"]["cell_id"])
            if c:
                c.origin = "accepted_suggestion"
                c.review_status = "accepted"
                db.commit()
            accepted.append(result)
    return {"accepted": accepted}


@router.get("/stacks/{stack_id}/suggestions")
def list_suggestions(
    stack_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)
):
    rows = db.scalars(
        select(SuggestionSet).where(SuggestionSet.stack_id == stack_id)
    ).all()
    out = []
    for s in rows:
        cells = []
        p = Path(s.path)
        if p.is_dir():
            import zarr

            root = zarr.open_group(str(p), mode="r")
            cells = [
                {
                    "id": g.attrs["cell_id"],
                    "bbox_zyx": g.attrs["bbox_zyx"],
                    "shape": list(g["mask"].shape),
                    "confidence": g.attrs.get("confidence"),
                }
                for g in root["cells"].values()
            ]
        elif p.is_file():
            cells = json.loads(p.read_text(encoding="utf-8")).get("cells", [])
        out.append(
            {"id": s.id, "model_id": s.model_id, "job_id": s.job_id, "cells": cells}
        )
    return out


@router.get("/planes/{plane_id}/pyramid/{level}/{column}/{row}")
def pyramid_tile(
    plane_id: str,
    level: int,
    column: int,
    row: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    import math, io
    from PIL import Image

    plane = db.get(StackPlane, plane_id)
    if not plane or plane.missing:
        raise HTTPException(404)
    maximum = math.ceil(math.log2(max(plane.width, plane.height)))
    if not 0 <= level <= maximum or column < 0 or row < 0:
        raise HTTPException(400, "Invalid pyramid tile")
    scale = 2 ** (maximum - level)
    tile = 512
    width = math.ceil(plane.width / scale)
    height = math.ceil(plane.height / scale)
    ow = min(tile, width - column * tile)
    oh = min(tile, height - row * tile)
    if ow <= 0 or oh <= 0:
        raise HTTPException(404)
    service = get_slide_service()
    path = Path(plane.absolute_path)
    info = service.info(path)
    chosen = max(
        (i for i, d in enumerate(info.level_downsamples) if d <= scale * 1.001), default=0
    )
    down = info.level_downsamples[chosen]
    rw = math.ceil(ow * scale / down)
    rh = math.ceil(oh * scale / down)
    if rw * rh > 4_000_000:
        x0, y0 = column * tile * scale, row * tile * scale
        image = service.overview_region(
            path, info, (x0, y0, x0 + ow * scale, y0 + oh * scale), (ow, oh)
        )
    else:
        data = service.read_tile(
            path, chosen, int(column * tile * scale / down),
            int(row * tile * scale / down), rw, rh, "png",
        )
        with Image.open(io.BytesIO(data)) as source:
            image = source.resize((ow, oh), Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=85)
    return Response(buffer.getvalue(), media_type="image/jpeg")
