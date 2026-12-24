"""Hard-delete a project under the pixcell-data quarantine contract.

Never permanently deletes scientific files (no ``rm -rf``). Working artifacts are
moved to ``_trash/<YYYY-MM-DD>_delete-project-<id>/``. Raw slides under
``source.permitted_roots`` are never touched. Before mutating the shared SQLite
catalog, a verified online backup is written under ``…/backups/``.
"""

from __future__ import annotations

import re
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote, urlparse

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from annotator_platform.config import get_settings
from annotator_platform.db.models import (
    AnnotationOp,
    Cell,
    CellPlaneMask,
    CoverageRegion,
    Job,
    ModelRegistry,
    Project,
    ProjectMember,
    Snapshot,
    SourceStack,
    StackPlane,
    StackRevision,
    SuggestionSet,
    WorkRegion,
)
from annotator_platform.db.simple_flow import CellSet, DetectionTile, ProposalReview, StackTrash


def _now_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _now_backup_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")


def _sqlite_file(url: str) -> Path | None:
    raw = (url or "").strip()
    if not raw.startswith("sqlite"):
        return None
    # sqlite:////abs/path, sqlite:///C:/abs (Windows), or sqlite:///rel/path
    parsed = urlparse(raw)
    path = unquote(parsed.path or "")
    if raw.startswith("sqlite:////"):
        path = "/" + path.lstrip("/")
    elif re.match(r"^/[A-Za-z]:[\\/]", path):
        # urlparse leaves a leading slash on Windows drive paths.
        path = path[1:]
    if not path:
        return None
    return Path(path)


def _data_root_for(storage_root: Path, db_path: Path | None) -> Path:
    """Prefer the six-folder ``data/`` home when recognizable."""
    if db_path and db_path.name == "annotator.db" and db_path.parent.is_dir():
        return db_path.parent
    if storage_root.name == "working" and (storage_root.parent / "annotator.db").is_file():
        return storage_root.parent
    if (storage_root / "annotator.db").is_file():
        return storage_root
    return storage_root


def _verified_sqlite_backup(db_path: Path, backups_dir: Path) -> str:
    backups_dir.mkdir(parents=True, exist_ok=True)
    dest = backups_dir / f"annotator-{_now_backup_stamp()}.db"
    with sqlite3.connect(db_path) as src, sqlite3.connect(dest) as dst:
        src.backup(dst)
    with sqlite3.connect(f"file:{dest}?mode=ro", uri=True) as check:
        result = check.execute("PRAGMA integrity_check").fetchone()[0]
    if result != "ok":
        dest.unlink(missing_ok=True)
        raise RuntimeError(f"SQLite backup integrity_check failed: {result}")
    return str(dest)


def _quarantine(path: Path, trash_root: Path, permitted: list[Path]) -> str | None:
    if not path.exists():
        return None
    resolved = path.resolve()
    for root in permitted:
        try:
            if resolved.is_relative_to(root.resolve()):
                # Never move or alter raw microscopy under permitted roots.
                return None
        except (OSError, ValueError):
            continue
    trash_root.mkdir(parents=True, exist_ok=True)
    dest = trash_root / path.name
    if dest.exists():
        dest = trash_root / f"{path.name}_{datetime.now(timezone.utc).strftime('%H%M%S')}"
    shutil.move(str(resolved), str(dest))
    return str(dest)


def hard_delete_project(db: Session, project: Project) -> dict:
    """Delete project rows and quarantine known storage artifacts (no permanent wipe)."""
    settings = get_settings()
    storage_root = settings.storage_root
    db_path = _sqlite_file(settings.database.url)
    data_root = _data_root_for(storage_root, db_path)
    permitted = settings.permitted_roots()
    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "-", project.name).strip("-")[:40] or "project"
    trash_root = data_root / "_trash" / f"{_now_stamp()}_delete-project-{safe_name}-{project.id[:8]}"
    moved: list[str] = []

    backup_path = None
    if db_path and db_path.is_file():
        backup_path = _verified_sqlite_backup(db_path, data_root / "backups")

    stacks = db.scalars(
        select(SourceStack).where(SourceStack.project_id == project.id)
    ).all()
    stack_ids = [s.id for s in stacks]
    plane_ids = (
        db.scalars(select(StackPlane.id).where(StackPlane.stack_id.in_(stack_ids))).all()
        if stack_ids
        else []
    )
    tile_ids = (
        db.scalars(
            select(DetectionTile.id).where(DetectionTile.stack_id.in_(stack_ids))
        ).all()
        if stack_ids
        else []
    )
    cell_ids = (
        db.scalars(select(Cell.id).where(Cell.stack_id.in_(stack_ids))).all()
        if stack_ids
        else []
    )
    job_ids = db.scalars(select(Job.id).where(Job.project_id == project.id)).all()
    cell_sets = db.scalars(
        select(CellSet).where(CellSet.project_id == project.id)
    ).all()

    for relative in (
        Path("cell_sets") / project.id,
        Path("simple_datasets") / project.id,
        Path("cascade_datasets") / project.id,
        Path("cascade_inputs") / project.id,
        Path("dataset_requests") / project.id,
        Path("tiles") / f"project_{project.id}_thumb.jpg",
        Path("working") / "projects" / project.id,
    ):
        for base in {storage_root, data_root}:
            moved_path = _quarantine(base / relative, trash_root, permitted)
            if moved_path:
                moved.append(moved_path)

    for cell in cell_sets:
        folder = Path(cell.path)
        if folder.is_dir():
            moved_path = _quarantine(folder, trash_root / "cell_folders", permitted)
            if moved_path:
                moved.append(moved_path)

    for stack_id in stack_ids:
        for relative in (
            Path("masks") / stack_id,
            Path("snapshots") / stack_id,
            Path("p") / stack_id,
            Path("working") / "p" / stack_id,
        ):
            for base in {storage_root, data_root}:
                moved_path = _quarantine(base / relative, trash_root, permitted)
                if moved_path:
                    moved.append(moved_path)

    for job_id in job_ids:
        for base in {storage_root, data_root}:
            moved_path = _quarantine(base / "jobs" / job_id, trash_root / "jobs", permitted)
            if moved_path:
                moved.append(moved_path)
            index = base / "detector-index" / f"{job_id}.sqlite"
            moved_path = _quarantine(index, trash_root / "detector-index", permitted)
            if moved_path:
                moved.append(moved_path)

    if job_ids:
        db.execute(delete(ProposalReview).where(ProposalReview.job_id.in_(job_ids)))
    if tile_ids:
        db.execute(delete(ProposalReview).where(ProposalReview.tile_id.in_(tile_ids)))
        db.execute(delete(DetectionTile).where(DetectionTile.id.in_(tile_ids)))
    if cell_ids:
        db.execute(delete(CellPlaneMask).where(CellPlaneMask.cell_id.in_(cell_ids)))
        db.execute(delete(Cell).where(Cell.id.in_(cell_ids)))
    if stack_ids:
        db.execute(delete(SuggestionSet).where(SuggestionSet.stack_id.in_(stack_ids)))
        db.execute(delete(CoverageRegion).where(CoverageRegion.stack_id.in_(stack_ids)))
        db.execute(delete(WorkRegion).where(WorkRegion.stack_id.in_(stack_ids)))
        db.execute(delete(AnnotationOp).where(AnnotationOp.stack_id.in_(stack_ids)))
        db.execute(delete(StackRevision).where(StackRevision.stack_id.in_(stack_ids)))
        db.execute(delete(StackTrash).where(StackTrash.stack_id.in_(stack_ids)))
        if plane_ids:
            db.execute(delete(StackPlane).where(StackPlane.id.in_(plane_ids)))
        db.execute(delete(SourceStack).where(SourceStack.id.in_(stack_ids)))

    db.execute(delete(CellSet).where(CellSet.project_id == project.id))
    db.execute(delete(Snapshot).where(Snapshot.project_id == project.id))
    db.execute(delete(Job).where(Job.project_id == project.id))
    db.execute(delete(ModelRegistry).where(ModelRegistry.project_id == project.id))
    db.execute(delete(ProjectMember).where(ProjectMember.project_id == project.id))
    db.execute(delete(Project).where(Project.id == project.id))
    db.commit()

    return {
        "deleted": True,
        "project_id": project.id,
        "backup": backup_path,
        "quarantined": moved,
        "trash": str(trash_root) if moved or trash_root.exists() else None,
    }
