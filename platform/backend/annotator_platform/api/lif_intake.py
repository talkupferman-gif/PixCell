"""LIF project intake: read-only originals, converted stacks in project storage."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from annotator_platform.api.routes import authorize_request
from annotator_platform.api.schemas import LifBrowseIn, LifImportIn, LifProjectCreate
from annotator_platform.config import get_settings
from annotator_platform.db.models import Project, ProjectMember, Role, User
from annotator_platform.db.session import get_db, sync_site_admins
from annotator_platform.services.auth import get_current_user
from annotator_platform.services.lif_intake import (
    import_lif_into_project,
    list_lif_entries,
    resolve_lif_file,
)
from annotator_platform.services.paths import project_converted_dir, resolve_under_import_roots

router = APIRouter(dependencies=[Depends(authorize_request)])


def _validate_grid(tile_size: int, overlap: int) -> tuple[int, int]:
    tile_size = int(tile_size)
    overlap = int(overlap)
    if tile_size < 256 or tile_size > 8192:
        raise HTTPException(422, "detector_tile_size must be 256..8192")
    if overlap < 0 or overlap >= tile_size:
        raise HTTPException(422, "detector_overlap must be >= 0 and < tile size")
    return tile_size, overlap


@router.get("/lif/import-roots")
def lif_import_roots(user: User = Depends(get_current_user)):
    roots = [str(path) for path in get_settings().import_roots()]
    return {"roots": roots}


@router.post("/lif/browse")
def browse_lif(body: LifBrowseIn, user: User = Depends(get_current_user)):
    folder = resolve_under_import_roots(body.path)
    if not folder.is_dir():
        raise HTTPException(400, "Not a directory")
    return {"path": str(folder), "entries": list_lif_entries(folder)}


@router.post("/projects/lif")
def create_lif_project(
    body: LifProjectCreate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    resolve_lif_file(body.lif_path)
    tile_size, overlap = _validate_grid(body.detector_tile_size, body.detector_overlap)
    workflow = body.workflow if body.workflow in {"two_model", "instance_masks"} else None
    if workflow is None:
        raise HTTPException(422, "workflow must be two_model or instance_masks")
    project = Project(
        name=body.name,
        description=body.description or "Converted from Leica LIF; original file stays read-only",
        source_folder="",
        detector_tile_size=tile_size,
        detector_overlap=overlap,
        workflow=workflow,
    )
    db.add(project)
    db.flush()
    converted = project_converted_dir(project.id)
    converted.mkdir(parents=True, exist_ok=True)
    project.source_folder = str(converted)
    db.add(ProjectMember(project_id=project.id, user_id=user.id, role=Role.owner))
    db.commit()
    db.refresh(project)
    sync_site_admins(db)
    try:
        result = import_lif_into_project(db, project, body.lif_path)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(500, f"LIF import failed: {exc}") from exc
    return {"id": project.id, "name": project.name, **result}


@router.post("/projects/{project_id}/lif-import")
def import_lif(
    project_id: str,
    body: LifImportIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    project = db.get(Project, project_id)
    if not project:
        raise HTTPException(404)
    try:
        return import_lif_into_project(db, project, body.lif_path)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(500, f"LIF import failed: {exc}") from exc
