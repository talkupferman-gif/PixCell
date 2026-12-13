"""Part-1 inference run create / list helpers."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from annotator_platform.db.models import Job, SourceStack, StackPlane, User
from annotator_platform.db.simple_flow import DetectionTile
from annotator_platform.services.jobs import create_and_submit_job, refresh_job_status
from annotator_platform.services.part1 import registry


def _worker() -> Path:
    return Path(__file__).resolve().parents[2] / "workers" / "detector_job.py"


def _rect(tile: DetectionTile) -> list[float]:
    return [tile.x, tile.y, tile.width, tile.height]


def tiles_for_stack(db: Session, stack_id: str, *, tile_size: int, overlap: int) -> list[DetectionTile]:
    return list(
        db.scalars(
            select(DetectionTile)
            .where(
                DetectionTile.stack_id == stack_id,
                DetectionTile.tile_size == tile_size,
                DetectionTile.overlap == overlap,
            )
            .order_by(DetectionTile.plane_id, DetectionTile.row, DetectionTile.col)
        )
    )


def start_runs(
    db: Session,
    *,
    stack: SourceStack,
    user: User,
    model_id: str,
    scope: Literal["stack", "tile"],
    tile_id: str | None = None,
    tile_size: int | None = None,
    overlap: int | None = None,
) -> dict[str, Any]:
    cfg_base = registry.model_runtime_config(db, model_id)
    batch_id = uuid.uuid4().hex
    runs: list[dict[str, Any]] = []

    if scope == "tile":
        if not tile_id:
            raise ValueError("tile_id required for tile scope")
        tile = db.get(DetectionTile, tile_id)
        if not tile or tile.stack_id != stack.id:
            raise LookupError("Tile unavailable")
        plane = db.get(StackPlane, tile.plane_id)
        if not plane or not plane.absolute_path:
            raise RuntimeError("Plane slide unavailable")
        config = {
            **cfg_base,
            "action": "cellfinder_detect",
            "stage": "part1",
            "batch_id": batch_id,
            "plane_id": tile.plane_id,
            "stack_id": stack.id,
            "tiles": [[tile.id, _rect(tile)]],
            "scope": "tile",
            "slide": plane.absolute_path,
        }
        job = create_and_submit_job(
            db,
            project_id=stack.project_id,
            kind="predict",
            user_id=user.id,
            config=config,
            command=["python", str(_worker()), "--job-dir", "."],
        )
        runs.append({"id": job.id, "status": job.status, "plane_id": tile.plane_id, "error": job.error_message})
        return {"batch_id": batch_id, "scope": scope, "runs": runs}

    # stack: one job per plane that has tiles
    size = tile_size or int(getattr(stack, "detector_tile_size", None) or 4096)
    ov = overlap if overlap is not None else int(getattr(stack, "detector_overlap", None) or 512)
    # Prefer project settings from first stack API fields if present on related project — fall back.
    all_tiles = tiles_for_stack(db, stack.id, tile_size=size, overlap=ov)
    if not all_tiles:
        # Try whatever tile sizes exist on the stack
        all_tiles = list(
            db.scalars(select(DetectionTile).where(DetectionTile.stack_id == stack.id))
        )
    by_plane: dict[str, list[DetectionTile]] = {}
    for tile in all_tiles:
        by_plane.setdefault(tile.plane_id, []).append(tile)
    if not by_plane:
        raise ValueError("No detection tiles on this stack. Open the box grid first.")

    for plane_id, plane_tiles in by_plane.items():
        plane = db.get(StackPlane, plane_id)
        if not plane or plane.missing or not plane.absolute_path:
            continue
        config = {
            **cfg_base,
            "action": "cellfinder_detect",
            "stage": "part1",
            "batch_id": batch_id,
            "plane_id": plane_id,
            "stack_id": stack.id,
            "tiles": [[t.id, _rect(t)] for t in plane_tiles],
            "scope": "stack",
            "slide": plane.absolute_path,
        }
        job = create_and_submit_job(
            db,
            project_id=stack.project_id,
            kind="predict",
            user_id=user.id,
            config=config,
            command=["python", str(_worker()), "--job-dir", "."],
        )
        runs.append({"id": job.id, "status": job.status, "plane_id": plane_id, "error": job.error_message})

    if not runs:
        raise RuntimeError("No usable planes with slides for this stack")
    return {"batch_id": batch_id, "scope": scope, "runs": runs}


def list_stack_runs(db: Session, stack: SourceStack, *, limit: int = 40) -> list[dict[str, Any]]:
    out = []
    for job in db.scalars(
        select(Job)
        .where(Job.project_id == stack.project_id, Job.kind == "predict")
        .order_by(Job.created_at.desc())
    ):
        cfg = json.loads(job.config_json or "{}")
        if cfg.get("action") != "cellfinder_detect":
            continue
        if cfg.get("stack_id") != stack.id:
            continue
        if cfg.get("stage") and cfg.get("stage") != "part1":
            continue
        # Hide retired CellFinder catalog models from Run/View menus.
        model_name = str(cfg.get("model_name") or "")
        family = str(cfg.get("family") or "")
        if "cellfinder" in model_name.lower() or family.startswith("cellfinder"):
            continue
        job = refresh_job_status(db, job)
        out.append(
            dict(
                id=job.id,
                name=cfg.get("model_name"),
                model_id=cfg.get("model_id"),
                family=cfg.get("family"),
                scope=cfg.get("scope"),
                plane_id=cfg.get("plane_id"),
                batch_id=cfg.get("batch_id"),
                status=job.status,
                total=len(cfg.get("tiles") or []),
                created_at=job.created_at.isoformat() if job.created_at else None,
                error=job.error_message,
            )
        )
        if len(out) >= limit:
            break
    return out


def is_part1_run(cfg: dict) -> bool:
    return cfg.get("action") == "cellfinder_detect" and (
        cfg.get("stage") == "part1" or "stage" not in cfg
    )
