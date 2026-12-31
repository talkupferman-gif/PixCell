"""Part-1 models: global registry, infer runs, commit, and train Save/Discard."""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, FiniteFloat
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from annotator_platform.config import get_settings
from annotator_platform.db.models import Job, SourceStack, StackPlane, User
from annotator_platform.db.session import get_db
from annotator_platform.db.simple_flow import DetectionTile, ProposalReview
from annotator_platform.services import detector_results as results
from annotator_platform.services.auth import get_current_user
from annotator_platform.services.job_monitor import monitor_fields
from annotator_platform.services.jobs import ACTIVE_JOB_STATUSES, refresh_job_status
from annotator_platform.services.part1 import registry, runs as part1_runs, train as part1_train
from annotator_platform.services.part1.hyperparams import schema_for_family
from annotator_platform.api.routes import authorize_request
from annotator_platform.api.simple_flow import _tile_dict
from annotator_platform.services.object_classes import (
    class_from_id,
    normalize_object_class,
    proposal_class_from_store,
)

router = APIRouter(dependencies=[Depends(authorize_request)])


# --- Registry -------------------------------------------------------------------------


@router.get("/models")
def list_models(stage: Literal["part1", "part2"] = "part1", db: Session = Depends(get_db)):
    return registry.list_models(db, stage=stage)


@router.get("/models/part1/{model_id}/history")
def model_history(model_id: str, db: Session = Depends(get_db)):
    try:
        return registry.list_model_history(db, model_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.delete("/models/part1/{model_id}")
def delete_model(
    model_id: str,
    remove_boxes: bool = True,
    db: Session = Depends(get_db),
):
    try:
        return registry.delete_model(db, model_id, remove_boxes=remove_boxes)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc


# --- Inference runs -------------------------------------------------------------------


class StartRun(BaseModel):
    model_id: str
    scope: Literal["stack", "tile"] = "tile"
    tile_id: str | None = None
    tile_size: int | None = None
    overlap: int | None = None
    force_cpu: bool = False


@router.post("/stacks/{stack_id}/part1/runs")
def start_run(
    stack_id: str,
    body: StartRun,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    stack = db.get(SourceStack, stack_id)
    if not stack:
        raise HTTPException(404, "Stack unavailable")
    try:
        return part1_runs.start_runs(
            db,
            stack=stack,
            user=user,
            model_id=body.model_id,
            scope=body.scope,
            tile_id=body.tile_id,
            tile_size=body.tile_size,
            overlap=body.overlap,
            force_cpu=body.force_cpu,
        )
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/stacks/{stack_id}/part1/runs")
def list_runs(stack_id: str, db: Session = Depends(get_db)):
    stack = db.get(SourceStack, stack_id)
    if not stack:
        raise HTTPException(404, "Stack unavailable")
    return part1_runs.list_stack_runs(db, stack)


def _run_progress(job: Job, cfg: dict[str, Any]) -> dict[str, Any]:
    """Queue/running phase plus window fraction from worker progress.json or sqlite."""
    status = str(job.status or "")
    phase = status if status else "waiting"
    windows_done = 0
    windows_total = 0
    fraction = float(job.progress or 0.0)
    if status == "completed":
        fraction = 1.0
    workdir = Path(job.output_path).parent if job.output_path else None
    if workdir:
        progress_path = workdir / "progress.json"
        if progress_path.is_file():
            try:
                payload = json.loads(progress_path.read_text(encoding="utf-8"))
                windows_done = int(payload.get("done") or 0)
                windows_total = int(payload.get("total") or 0)
                if payload.get("fraction") is not None:
                    fraction = float(payload["fraction"])
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                pass
        elif status == "running":
            sqlite_path = workdir / "output" / "boxes.sqlite"
            if sqlite_path.is_file():
                try:
                    with closing(sqlite3.connect(f"file:{sqlite_path}?mode=ro", uri=True)) as conn:
                        windows_done = int(
                            conn.execute("select count(*) from processed").fetchone()[0]
                        )
                except (OSError, sqlite3.Error):
                    windows_done = 0
    if windows_total <= 0 and cfg.get("tiles"):
        # Approximate planned windows (1024 / stride 768) without importing the worker.
        size, stride = 1024, 768

        def _starts(length: int) -> int:
            if length <= size:
                return 1
            return len([*range(0, length - size, stride), length - size])

        for _tile_id, rect in cfg.get("tiles") or []:
            if not isinstance(rect, (list, tuple)) or len(rect) < 4:
                continue
            _x, _y, w, h = rect[:4]
            windows_total += _starts(int(w)) * _starts(int(h))
    if windows_total > 0 and status == "running" and fraction <= 0 and windows_done:
        fraction = windows_done / windows_total
    if status in {"waiting", "queued"}:
        fraction = 0.0
    return dict(
        phase=phase,
        progress=max(0.0, min(1.0, fraction)),
        windows_done=windows_done,
        windows_total=windows_total,
    )


@router.get("/part1/runs/{run_id}")
def get_run(run_id: str, db: Session = Depends(get_db)):
    job = db.get(Job, run_id)
    if not job:
        raise HTTPException(404, "Run unavailable")
    cfg = json.loads(job.config_json or "{}")
    if not part1_runs.is_part1_run(cfg):
        raise HTTPException(404, "Run unavailable")
    job, cfg, fallback_from = part1_runs.resolve_run_with_cpu_fallback(db, job)
    progress = _run_progress(job, cfg)
    out = dict(
        id=job.id,
        status=job.status,
        name=cfg.get("model_name"),
        model_id=cfg.get("model_id"),
        scope=cfg.get("scope"),
        plane_id=cfg.get("plane_id"),
        stack_id=cfg.get("stack_id"),
        batch_id=cfg.get("batch_id"),
        total=len(cfg.get("tiles") or []),
        error=job.error_message,
        created_at=job.created_at.isoformat() if job.created_at else None,
        force_cpu=bool(cfg.get("force_cpu")),
        **progress,
    )
    if fallback_from:
        out["fallback_from"] = fallback_from
        out["fallback_reason"] = "gpu_queue_timeout"
    out.update(monitor_fields(db, job, refresh=False))
    return out


def _run_context(db, job_id, *, stack_id=None, tile=None):
    stack_id = tile.stack_id if tile else stack_id
    job = db.get(Job, job_id)
    stack = db.get(SourceStack, stack_id)
    if not job or not stack or job.project_id != stack.project_id:
        raise HTTPException(404, "Run unavailable")
    cfg = json.loads(job.config_json)
    if not part1_runs.is_part1_run(cfg) or cfg.get("stack_id") != stack_id:
        raise HTTPException(404, "Run unavailable")
    if tile and cfg.get("plane_id") != tile.plane_id:
        raise HTTPException(422, "Run belongs to another plane")
    return refresh_job_status(db, job), cfg


def _store(job) -> Path | None:
    return Path(job.output_path) / "boxes.sqlite" if job.output_path else None


def _finished_store(job):
    path = _store(job)
    if job.status != "completed" or not path or not path.is_file():
        raise HTTPException(409, "The run has not finished")
    return path


def _run_index(job, cfg, wait=5.0):
    path = _finished_store(job)
    try:
        index = results.ensure_index(job.id, path, cfg, wait)
    except RuntimeError as exc:
        raise HTTPException(500, str(exc))
    if index is None:
        raise HTTPException(409, "The run's results are still being prepared. Try again shortly.")
    return index


def _deletable(db, job):
    job = refresh_job_status(db, job)
    if job.status in ACTIVE_JOB_STATUSES:
        raise HTTPException(409, "The run is still in progress")
    return job


@router.delete("/part1/runs/{run_id}")
def delete_run(run_id: str, remove_boxes: bool = False, db: Session = Depends(get_db)):
    job = db.get(Job, run_id)
    if not job:
        raise HTTPException(404, "Run unavailable")
    cfg = json.loads(job.config_json or "{}")
    if not part1_runs.is_part1_run(cfg):
        raise HTTPException(404, "Run unavailable")
    return results.delete_run(
        db, _deletable(db, job), cfg, remove_boxes, get_settings().storage_path("jobs")
    )


class BulkScope(BaseModel):
    threshold: float = Field(0.4, ge=0.05, le=1)


class TileBulk(BulkScope):
    version: int = Field(ge=0)


@router.post("/stacks/{stack_id}/part1/runs/{run_id}/commit")
def commit_stack(stack_id: str, run_id: str, body: BulkScope, db: Session = Depends(get_db)):
    job, cfg = _run_context(db, run_id, stack_id=stack_id)
    return results.commit(db, run_id, cfg, _run_index(job, cfg), body.threshold)


@router.post("/detection-tiles/{tile_id}/part1/runs/{run_id}/commit")
def commit_tile(tile_id: str, run_id: str, body: TileBulk, db: Session = Depends(get_db)):
    tile = db.get(DetectionTile, tile_id)
    if not tile:
        raise HTTPException(404)
    job, cfg = _run_context(db, run_id, tile=tile)
    if tile.complete:
        raise HTTPException(409, "Tile is complete; reopen it before committing boxes")
    try:
        out = results.commit(
            db, run_id, cfg, _run_index(job, cfg), body.threshold, only_tile=tile_id, expected_version=body.version
        )
    except results.StaleTile:
        raise HTTPException(409, "Tile changed. Reload the tile.")
    db.refresh(tile)
    return dict(**out, tile=_tile_dict(tile))


@router.post("/detection-tiles/{tile_id}/part1/runs/{run_id}/discard")
def discard_tile(tile_id: str, run_id: str, body: BulkScope, db: Session = Depends(get_db)):
    tile = db.get(DetectionTile, tile_id)
    if not tile:
        raise HTTPException(404)
    job, cfg = _run_context(db, run_id, tile=tile)
    out = results.discard(db, run_id, cfg, _run_index(job, cfg), body.threshold, only_tile=tile_id)
    db.refresh(tile)
    return dict(**out, tile=_tile_dict(tile))


def _tile_proposal_count(job: Job, tile: DetectionTile, *, floor: float = 0.05) -> int:
    """How many proposals overlap this tile (any review state) at a low score floor."""
    path = _store(job)
    if not path or not path.is_file():
        return 0
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
            # spatial may be missing until the run finishes indexing
            try:
                return int(
                    conn.execute(
                        """select count(*) from spatial s
                        cross join raw on raw.id=s.id
                        where s.x0<? and s.x1>? and s.y0<? and s.y1>? and raw.score>=?""",
                        (tile.x + tile.width, tile.x, tile.y + tile.height, tile.y, floor),
                    ).fetchone()[0]
                )
            except sqlite3.Error:
                return int(
                    conn.execute(
                        """select count(*) from raw
                        where x0<? and x1>? and y0<? and y1>? and score>=?""",
                        (tile.x + tile.width, tile.x, tile.y + tile.height, tile.y, floor),
                    ).fetchone()[0]
                )
    except (OSError, sqlite3.Error):
        return 0


@router.get("/detection-tiles/{tile_id}/part1/runs")
def tile_runs(tile_id: str, db: Session = Depends(get_db)):
    tile = db.get(DetectionTile, tile_id)
    if not tile:
        raise HTTPException(404)
    stack = db.get(SourceStack, tile.stack_id)
    rows = []
    for row in part1_runs.list_stack_runs(db, stack, limit=60):
        if row.get("plane_id") != tile.plane_id:
            continue
        if row.get("status") != "completed":
            continue
        job = db.get(Job, row["id"])
        if not job:
            continue
        cfg = json.loads(job.config_json or "{}")
        tile_ids = {t[0] for t in (cfg.get("tiles") or []) if isinstance(t, (list, tuple)) and t}
        # Skip other-tile scoped runs that never targeted this tile.
        if tile_ids and tile.id not in tile_ids and cfg.get("scope") == "tile":
            continue
        count = _tile_proposal_count(job, tile)
        if count <= 0:
            # No boxes on this tile — hide empty YOLO/stack runs from the selector.
            continue
        row = dict(row)
        row["proposal_count"] = count
        rows.append(row)
    return rows


@router.get("/detection-tiles/{tile_id}/part1/runs/{run_id}/proposals")
def tile_proposals(
    tile_id: str,
    run_id: str,
    threshold: float = Query(0.4, ge=0.05, le=1),
    db: Session = Depends(get_db),
):
    tile = db.get(DetectionTile, tile_id)
    if not tile:
        raise HTTPException(404)
    job, cfg = _run_context(db, run_id, tile=tile)
    path = _store(job)
    if not path or not path.is_file():
        raise HTTPException(409, "Waiting for detector results")
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        columns = {row[1] for row in conn.execute("pragma table_info(raw)")}
        class_sql = "raw.class" if "class" in columns else "0"
        rows = conn.execute(
            f"""select raw.id,raw.score,raw.x0,raw.y0,raw.x1,raw.y1,{class_sql}
            from spatial s cross join raw on raw.id=s.id where s.x0<? and s.x1>? and s.y0<? and s.y1>? and raw.score>=?
            order by raw.score desc""",
            (tile.x + tile.width, tile.x, tile.y + tile.height, tile.y, threshold),
        ).fetchall()
    ids = [r[0] for r in rows]
    reviews = {}
    for off in range(0, len(ids), 500):
        reviews.update(
            {
                r.proposal: r
                for r in db.scalars(
                    select(ProposalReview).where(
                        ProposalReview.job_id == run_id,
                        ProposalReview.proposal.in_(ids[off : off + 500]),
                    )
                )
            }
        )
    output = []
    owners: dict[str, dict] = {}
    for ident, score, x0, y0, x1, y1, class_id in rows:
        box = [x0, y0, x1, y1]
        review = reviews.get(ident)
        saved = None
        if review and review.box_id:
            if review.tile_id not in owners:
                owners[review.tile_id] = {
                    b["id"]: b
                    for b in json.loads(db.get(DetectionTile, review.tile_id).boxes_json or "[]")
                    if not b.get("deleted")
                }
            saved = owners[review.tile_id].get(review.box_id)
        output.append(
            dict(
                id=ident,
                score=score,
                xyxy=box,
                object_class=class_from_id(class_id),
                saved=saved,
                owner=review.tile_id if review else None,
                reviewed=bool(review),
            )
        )
    return output


class Decision(BaseModel):
    decision: Literal["accept", "reject"]
    version: int
    bounds: tuple[FiniteFloat, FiniteFloat, FiniteFloat, FiniteFloat] | None = None
    object_class: str | None = None


@router.post("/detection-tiles/{tile_id}/part1/runs/{run_id}/proposals/{proposal}")
def review_proposal(
    tile_id: str,
    run_id: str,
    proposal: int,
    body: Decision,
    db: Session = Depends(get_db),
):
    tile = db.get(DetectionTile, tile_id)
    if not tile:
        raise HTTPException(404)
    if tile.complete:
        raise HTTPException(409, "Tile is complete; reopen it before reviewing proposals")
    job, cfg = _run_context(db, run_id, tile=tile)
    path = _store(job)
    if not path or not path.is_file():
        raise HTTPException(409, "Waiting for detector results")
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        row = conn.execute(
            """select raw.x0,raw.y0,raw.x1,raw.y1 from spatial s cross join raw on raw.id=s.id
            where s.id=? and s.x0<? and s.x1>? and s.y0<? and s.y1>?""",
            (proposal, tile.x + tile.width, tile.x, tile.y + tile.height, tile.y),
        ).fetchone()
        stored_class = proposal_class_from_store(conn, proposal)
    if not row:
        raise HTTPException(404, "Proposal unavailable on this tile")
    existing = db.get(ProposalReview, (run_id, proposal))
    if existing:
        return dict(tile=_tile_dict(tile), owner=existing.tile_id, box_id=existing.box_id)
    boxes = json.loads(tile.boxes_json or "[]")
    ident = None
    if body.decision == "accept":
        a, b, c, d = body.bounds or [float(v) for v in row]
        x, y = (a + c) / 2, (b + d) / 2
        plane = db.get(StackPlane, tile.plane_id)
        if not (
            0 <= a < c <= plane.width
            and 0 <= b < d <= plane.height
            and tile.x <= x <= tile.x + tile.width
            and tile.y <= y <= tile.y + tile.height
        ):
            raise HTTPException(422, "The box must be inside the slide and centred on the current tile")
        ident = uuid.uuid4().hex
        boxes.append(
            dict(
                id=ident,
                xyxy=[a, b, c, d],
                target_xy=[x, y],
                deleted=False,
                source_run=run_id,
                source_model=cfg.get("model_name"),
                source_model_id=cfg.get("model_id"),
                proposal_id=proposal,
                object_class=normalize_object_class(body.object_class or stored_class),
            )
        )
        tile.boxes_json = json.dumps(boxes)
        tile.version = body.version + 1
    db.add(ProposalReview(job_id=run_id, proposal=proposal, tile_id=tile.id, box_id=ident))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Proposal already reviewed. Reload the tile.")
    db.refresh(tile)
    return dict(tile=_tile_dict(tile), owner=tile.id, box_id=ident)


@router.get("/stacks/{stack_id}/part1/runs/{run_id}/summary")
def run_summary(
    stack_id: str,
    run_id: str,
    threshold: float = Query(0.4, ge=0.05, le=1),
    tile: str | None = None,
    db: Session = Depends(get_db),
):
    job, cfg = _run_context(db, run_id, stack_id=stack_id)
    path = _store(job)
    finished = job.status == "completed" and bool(path and path.is_file())
    try:
        index = results.ensure_index(job.id, path, cfg, wait=5.0) if finished else None
    except RuntimeError as exc:
        raise HTTPException(500, str(exc))
    data = results.summary(db, run_id, cfg, index, threshold, only_tile=tile)
    return dict(
        id=job.id,
        status=job.status,
        plane_id=cfg.get("plane_id"),
        ready=index is not None,
        preparing=finished and index is None,
        **data,
    )


# --- Training -------------------------------------------------------------------------


class TrainBody(BaseModel):
    model_id: str
    tile_ids: list[str] = Field(default_factory=list)
    hyperparameters: dict[str, Any] | None = None
    name_hint: str | None = None


@router.get("/projects/{project_id}/part1/train/defaults")
def train_defaults(
    project_id: str,
    model_id: str | None = None,
    db: Session = Depends(get_db),
):
    tiles = part1_train.complete_tiles(db, project_id)
    family = "yolo11"
    if model_id:
        try:
            family = registry.get_model(db, model_id).architecture
        except LookupError:
            pass
    return dict(
        tile_ids=[t["id"] for t in tiles],
        tiles=tiles,
        family=family,
        schema=schema_for_family(family),
        models=registry.list_models(db)["models"],
    )


@router.post("/projects/{project_id}/part1/train")
def start_train(
    project_id: str,
    body: TrainBody,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if not body.tile_ids:
        raise HTTPException(422, "Select at least one complete tile")
    try:
        return part1_train.start_train(
            db,
            project_id=project_id,
            user=user,
            parent_model_id=body.model_id,
            tile_ids=body.tile_ids,
            hyperparameters=body.hyperparameters,
            name_hint=body.name_hint,
        )
    except (LookupError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/part1/train/{train_id}")
def get_train(train_id: str, db: Session = Depends(get_db)):
    try:
        return part1_train.train_status(db, train_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


class SaveBody(BaseModel):
    name: str = Field(min_length=1, max_length=128)


@router.post("/part1/train/{train_id}/save")
def save_train(train_id: str, body: SaveBody, db: Session = Depends(get_db)):
    try:
        return part1_train.save_train(db, train_id, body.name)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/part1/train/{train_id}/discard")
def discard_train(train_id: str, db: Session = Depends(get_db)):
    try:
        return part1_train.discard_train(db, train_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
