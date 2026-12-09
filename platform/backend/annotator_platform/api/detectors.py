"""Stage-one detector registry, inference and immutable proposal review."""

import json
import hashlib
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, FiniteFloat
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from annotator_platform.config import get_settings
from annotator_platform.db.cascade import CascadeItem
from annotator_platform.db.models import (
    Job,
    ModelRegistry,
    SourceStack,
    StackPlane,
    User,
)
from annotator_platform.db.session import get_db
from annotator_platform.db.simple_flow import DetectionTile, ProposalReview
from annotator_platform.services.auth import get_current_user
from annotator_platform.services import detector_results as results
from annotator_platform.services.jobs import ACTIVE_JOB_STATUSES, create_and_submit_job, refresh_job_status
from .routes import authorize_request
from .simple_flow import _tile_dict

from annotator_platform.services.detector_catalog import (
    ALL_FAMILIES,
    COCO_SEEDS,
    DETECTOR_ARCHITECTURES,
    FAMILY,
    LABELS,
    PRETRAINED,
    WHOLE_CELL,
)


router = APIRouter(dependencies=[Depends(authorize_request)])


def pretrained_digest(runtime, filename):
    manifest = runtime / "weights.sha256"
    if get_settings().astroseg.detector_runtime_root:
        manifest = get_settings().astroseg.detector_runtime_root / "whole-cell-v1/weights.sha256"
    if manifest.is_file() and (runtime / filename).is_file():
        for line in manifest.read_text().splitlines():
            fields = line.split()
            if len(fields) == 2 and fields[1] == filename:
                return fields[0]
    return None


def root():
    configured = get_settings().astroseg.detector_model_root
    if not configured:
        raise HTTPException(
            422,
            "Configure astroseg.detector_model_root to register cluster checkpoints",
        )
    return Path(configured).resolve()


def bind_runtime(config):
    runtime_root = get_settings().astroseg.detector_runtime_root or root()
    family = config.get("family")
    if family in WHOLE_CELL:
        config.update(runtime=str(runtime_root / "whole-cell-v1"), family=family)
    elif family == FAMILY or family is None:
        config.update(runtime=str(runtime_root / "runtime-v12"), family=FAMILY)
    else:
        raise HTTPException(422, f"Unknown detector family {family!r}")
    return config


def submit(db, project_id, user, config, kind):
    worker = Path(__file__).resolve().parents[1] / "workers" / "detector_job.py"
    bind_runtime(config)
    job = create_and_submit_job(
        db,
        project_id=project_id,
        kind=kind,
        user_id=user.id,
        config=config,
        command=["python", str(worker), "--job-dir", "."],
    )
    return {"id": job.id, "status": job.status, "error": job.error_message}


def register_seeds(db, project_id):
    """Give installed immutable seeds real project IDs for auth and model lineage."""
    if not get_settings().astroseg.detector_model_root:
        return
    runtime = root() / "whole-cell-v1"
    pending = []
    for family, (name, filename) in PRETRAINED.items():
        sha = pretrained_digest(runtime, filename)
        if not sha:
            continue
        ident = str(uuid.uuid5(uuid.NAMESPACE_URL, f"astroseg/{project_id}/{family}/{sha}"))
        if db.get(ModelRegistry, ident) is None:
            pending.append(dict(id=ident, project_id=project_id, name=name, architecture=family,
                                checkpoint_format=family, checkpoint_path=str(runtime / filename),
                                metrics_json=json.dumps(dict(sha256=sha, seed=True))))
    if pending:
        db.execute(insert(ModelRegistry).values(pending).on_conflict_do_nothing(index_elements=["id"]))
        db.commit()


def family_listing():
    """Every selectable family, and whether its seed checkpoint is installed."""
    configured = get_settings().astroseg.detector_model_root
    runtime = Path(configured).resolve() / "whole-cell-v1" if configured else None
    rows = []
    for family in ALL_FAMILIES:
        seed = PRETRAINED.get(family)
        rows.append(
            dict(
                id=family,
                label=LABELS[family],
                coco_seed=family in COCO_SEEDS,
                # None: the family ships no seed (register a checkpoint instead).
                seed_installed=None
                if not seed
                else bool(runtime and pretrained_digest(runtime, seed[1])),
            )
        )
    return rows


@router.get("/projects/{project_id}/box-detectors")
def registry(project_id: str, db: Session = Depends(get_db)):
    for pending in db.scalars(
        select(Job).where(
            Job.project_id == project_id,
            Job.kind == "train",
            Job.status.in_(["queued", "running"]),
        )
    ):
        if json.loads(pending.config_json).get("family") in DETECTOR_ARCHITECTURES:
            refresh_job_status(db, pending)
    register_seeds(db, project_id)
    models = [
        m
        for m in db.scalars(
            select(ModelRegistry).where(
                ModelRegistry.project_id == project_id,
                ModelRegistry.architecture.in_(DETECTOR_ARCHITECTURES),
            )
        )
        if not removed(m)
    ]
    return dict(
        families=family_listing(),
        models=[
            dict(
                id=m.id,
                name=m.name,
                parent=m.parent_model_id,
                architecture=m.architecture,
                label=LABELS.get(m.architecture, m.architecture),
                metrics=json.loads(m.metrics_json),
            )
            for m in models
        ],
        files=[
            str(p.relative_to(root()))
            for pattern in ("*.pt", "uploads/**/*.pt", "runtime-v12/cellsam_v1.2/*.pt")
            for p in sorted(root().glob(pattern))
            if p.resolve().is_relative_to(root()) and p.is_file()
        ]
        if get_settings().astroseg.detector_model_root
        else [],
    )


def removed(model) -> bool:
    """Deleted detectors keep their row as a tombstone, so installed seeds are not registered again."""
    return bool(json.loads(model.metrics_json or "{}").get("deleted"))


def detector_runs(db, project_id, model):
    """Every Stage-1 run of this detector in the project, on any stack or plane."""
    for job in db.scalars(select(Job).where(Job.project_id == project_id, Job.kind == "predict")):
        cfg = json.loads(job.config_json)
        if cfg.get("action") == "cellfinder_detect" and (
            cfg.get("model_id") == model.id
            or (not cfg.get("model_id") and cfg.get("checkpoint") == model.checkpoint_path)
        ):
            yield job, cfg


def deletable(db, job):
    job = refresh_job_status(db, job)
    if job.status in ACTIVE_JOB_STATUSES:
        raise HTTPException(409, "The run is still in progress. Cancel it or wait for it to finish, then delete it.")
    return job


@router.delete("/projects/{project_id}/box-detectors/{model_id}")
def delete_detector(
    project_id: str,
    model_id: str,
    remove_boxes: bool = False,
    db: Session = Depends(get_db),
):
    """Remove a detector from this project for good, with all of its runs.

    Checkpoint files are shared with other deployments and are never deleted.
    """
    model = db.get(ModelRegistry, model_id)
    if not model or model.project_id != project_id or model.architecture not in DETECTOR_ARCHITECTURES or removed(model):
        raise HTTPException(404, "Detector unavailable")
    runs = list(detector_runs(db, project_id, model))
    for job, _cfg in runs:
        deletable(db, job)
    out = dict(runs=0, removed=0, kept=0)
    for job, cfg in runs:
        done = results.delete_run(db, job, cfg, remove_boxes, get_settings().storage_path("jobs"))
        out["runs"] += 1
        out["removed"] += done["removed"]
        out["kept"] += done["kept"]
    model = db.get(ModelRegistry, model_id)
    model.metrics_json = json.dumps({**json.loads(model.metrics_json or "{}"), "deleted": True})
    db.commit()
    return dict(**out, name=model.name)


class Registration(BaseModel):
    checkpoint: str
    name: str = Field(min_length=1, max_length=200)
    family: Literal["cellfinder-v1.2"] = FAMILY


@router.post("/projects/{project_id}/box-detectors")
def register(
    project_id: str,
    body: Registration,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    path = (root() / body.checkpoint).resolve()
    if not path.is_relative_to(root()) or path.suffix != ".pt" or not path.is_file():
        raise HTTPException(422, "Choose a checkpoint within the detector model folder")
    return submit(
        db,
        project_id,
        user,
        dict(action="register", name=body.name, checkpoint=str(path), family=body.family),
        "train",
    )


DetectorFamily = Literal[ALL_FAMILIES]


class Run(BaseModel):
    family: DetectorFamily | None = None
    model_id: str
    scope: Literal["tile", "plane"] = "tile"


def model_config(db, project_id, ident, expected_family=None):
    model = db.get(ModelRegistry, ident)
    if (
        not model
        or model.project_id != project_id
        or model.architecture not in DETECTOR_ARCHITECTURES
        or removed(model)
    ):
        raise HTTPException(422, "Choose a registered project detector")
    if expected_family and expected_family != model.architecture:
        raise HTTPException(422, "Detector family does not match the selected checkpoint")
    cfg = dict(
        checkpoint=model.checkpoint_path,
        model_id=model.id,
        model_name=model.name,
        sha256=json.loads(model.metrics_json).get("sha256"),
        family=model.architecture,
    )
    return bind_runtime(cfg)


def grid(db, tile):
    return db.scalars(
        select(DetectionTile)
        .where(
            DetectionTile.plane_id == tile.plane_id,
            DetectionTile.tile_size == tile.tile_size,
            DetectionTile.overlap == tile.overlap,
        )
        .order_by(DetectionTile.row, DetectionTile.col)
    ).all()


def rect(tile):
    return [tile.x, tile.y, tile.width, tile.height]


@router.get("/detection-tiles/{tile_id}/neighbor-boxes")
def neighbor_boxes(tile_id: str, db: Session = Depends(get_db)):
    tile = db.get(DetectionTile, tile_id)
    neighbors = db.scalars(
        select(DetectionTile).where(
            DetectionTile.id != tile.id,
            DetectionTile.plane_id == tile.plane_id,
            DetectionTile.x < tile.x + tile.width,
            DetectionTile.x + DetectionTile.width > tile.x,
            DetectionTile.y < tile.y + tile.height,
            DetectionTile.y + DetectionTile.height > tile.y,
        )
    )
    result = []
    for neighbor in neighbors:
        for box in json.loads(neighbor.boxes_json):
            a, b, c, d = box["xyxy"]
            if (
                not box.get("deleted")
                and a < tile.x + tile.width
                and c > tile.x
                and b < tile.y + tile.height
                and d > tile.y
            ):
                result.append({**box, "owner": neighbor.id})
    return result


@router.post("/detection-tiles/{tile_id}/detector-runs")
def start(
    tile_id: str,
    body: Run,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    tile = db.get(DetectionTile, tile_id)
    project = db.get(SourceStack, tile.stack_id).project_id
    config = model_config(db, project, body.model_id, body.family)
    tiles = grid(db, tile) if body.scope == "plane" else [tile]
    config.update(
        action="cellfinder_detect",
        plane_id=tile.plane_id,
        stack_id=tile.stack_id,
        tiles=[[t.id, rect(t)] for t in tiles],
        scope=body.scope,
        slide=db.get(StackPlane, tile.plane_id).absolute_path,
    )
    return submit(db, project, user, config, "predict")


def store(job):
    return Path(job.output_path) / "boxes.sqlite" if job.output_path else None


def connect(path):
    return closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True))


@router.get("/detection-tiles/{tile_id}/detector-runs")
def runs(tile_id: str, db: Session = Depends(get_db)):
    tile = db.get(DetectionTile, tile_id)
    project = db.get(SourceStack, tile.stack_id).project_id
    result = []
    for job in db.scalars(
        select(Job)
        .where(Job.project_id == project, Job.kind == "predict")
        .order_by(Job.created_at.desc())
    ):
        cfg = json.loads(job.config_json)
        if cfg.get("action") != "cellfinder_detect" or cfg["plane_id"] != tile.plane_id:
            continue
        job = refresh_job_status(db, job)
        path = store(job)
        complete = 0
        covered = False
        if path and path.is_file():
            with connect(path) as conn:
                if conn.execute(
                    "select 1 from sqlite_master where name='completed'"
                ).fetchone():
                    complete, covered = conn.execute(
                        "select count(*),max(tile=?) from completed", (tile.id,)
                    ).fetchone()
        result.append(
            dict(
                id=job.id,
                name=cfg["model_name"],
                scope=cfg["scope"],
                status=job.status,
                processed=bool(covered),
                completed=complete,
                total=len(cfg["tiles"]),
                error=job.error_message,
            )
        )
    return result


def run_store(db, tile, job_id):
    job = db.get(Job, job_id)
    if not job or job.project_id != db.get(SourceStack, tile.stack_id).project_id:
        raise HTTPException(404, "Run unavailable")
    cfg = json.loads(job.config_json)
    if cfg.get("action") != "cellfinder_detect" or cfg["plane_id"] != tile.plane_id:
        raise HTTPException(422, "Run belongs to another plane")
    path = store(job)
    if not path or not path.is_file():
        raise HTTPException(409, "Waiting for detector results")
    return path


@router.post("/detection-tiles/{tile_id}/detector-runs/{job_id}/retry")
def retry(
    tile_id: str,
    job_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    tile = db.get(DetectionTile, tile_id)
    job = db.get(Job, job_id)
    project = db.get(SourceStack, tile.stack_id).project_id
    if not job or job.project_id != project:
        raise HTTPException(404)
    job = refresh_job_status(db, job)
    config = json.loads(job.config_json)
    if (
        config.get("action") != "cellfinder_detect"
        or config["plane_id"] != tile.plane_id
        or job.status not in ("failed", "canceled")
    ):
        raise HTTPException(409, "Retry a stopped detector run")
    path = store(job)
    config = {
        k: v
        for k, v in config.items()
        if not k.startswith("_") and k != "resume_database"
    }
    if path and path.exists():
        config["resume_database"] = str(path)
    return submit(db, project, user, config, "predict")


@router.get("/detection-tiles/{tile_id}/detector-runs/{job_id}")
def proposals(
    tile_id: str,
    job_id: str,
    threshold: float = Query(0.4, ge=0.05, le=1),
    db: Session = Depends(get_db),
):
    tile = db.get(DetectionTile, tile_id)
    with connect(run_store(db, tile, job_id)) as conn:
        rows = conn.execute(
            """select raw.id,raw.score,raw.x0,raw.y0,raw.x1,raw.y1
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
                        ProposalReview.job_id == job_id,
                        ProposalReview.proposal.in_(ids[off : off + 500]),
                    )
                )
            }
        )
    output = []
    owners = {}
    for ident, score, *box in rows:
        review = reviews.get(ident)
        saved = None
        if review and review.box_id:
            if review.tile_id not in owners:
                owners[review.tile_id] = {
                    b["id"]: b
                    for b in json.loads(
                        db.get(DetectionTile, review.tile_id).boxes_json
                    )
                    if not b.get("deleted")
                }
            saved = owners[review.tile_id].get(review.box_id)
        output.append(
            dict(
                id=ident,
                score=score,
                xyxy=box,
                saved=saved,
                owner=review.tile_id if review else None,
                reviewed=bool(review),
            )
        )
    return output


class BulkScope(BaseModel):
    threshold: float = Field(0.4, ge=0.05, le=1)


class TileBulk(BulkScope):
    version: int = Field(ge=0)


def run_context(db, job_id, *, stack_id=None, tile=None):
    """The detector job behind a bulk action, checked against the stack or tile it is used on."""
    stack_id = tile.stack_id if tile else stack_id
    job = db.get(Job, job_id)
    stack = db.get(SourceStack, stack_id)
    if not job or not stack or job.project_id != stack.project_id:
        raise HTTPException(404, "Run unavailable")
    cfg = json.loads(job.config_json)
    if cfg.get("action") != "cellfinder_detect" or cfg.get("stack_id") != stack_id:
        raise HTTPException(404, "Run unavailable")
    if tile and cfg.get("plane_id") != tile.plane_id:
        raise HTTPException(422, "Run belongs to another plane")
    return refresh_job_status(db, job), cfg


def finished_store(job):
    path = store(job)
    if job.status != "completed" or not path or not path.is_file():
        raise HTTPException(409, "The run has not finished")
    return path


def run_index(job, cfg, wait=5.0):
    """The per-run proposal index, or 409 while it is still being built (first use of a big run)."""
    path = finished_store(job)
    try:
        index = results.ensure_index(job.id, path, cfg, wait)
    except RuntimeError as exc:
        raise HTTPException(500, str(exc))
    if index is None:
        raise HTTPException(409, "The run's results are still being prepared. Try again in a minute.")
    return index


@router.get("/stacks/{stack_id}/planes/{plane_id}/detector-runs")
def plane_runs(stack_id: str, plane_id: str, names_only: bool = False, db: Session = Depends(get_db)):
    """Saved detector runs for one plane, with what has been done with their proposals."""
    stack = db.get(SourceStack, stack_id)
    plane = db.get(StackPlane, plane_id)
    if not stack or not plane or plane.stack_id != stack_id:
        raise HTTPException(404, "Plane unavailable")
    result = []
    for job in db.scalars(
        select(Job)
        .where(Job.project_id == stack.project_id, Job.kind == "predict")
        .order_by(Job.created_at.desc())
    ):
        cfg = json.loads(job.config_json)
        if cfg.get("action") != "cellfinder_detect" or cfg.get("plane_id") != plane_id:
            continue
        if names_only:
            result.append(dict(id=job.id, name=cfg.get("model_name"), status=job.status,
                               scope=cfg.get("scope"), created_at=job.created_at))
            continue
        job = refresh_job_status(db, job)
        path = store(job)
        done = 0
        if path and path.is_file():
            with connect(path) as conn:
                if conn.execute("select 1 from sqlite_master where name='completed'").fetchone():
                    done = conn.execute("select count(*) from completed").fetchone()[0]
        result.append(
            dict(
                id=job.id,
                name=cfg.get("model_name"),
                family=cfg.get("family"),
                scope=cfg.get("scope"),
                status=job.status,
                completed=done,
                total=len(cfg.get("tiles", [])),
                created_at=job.created_at.isoformat() if job.created_at else None,
                error=job.error_message,
            )
        )
        if len(result) >= 30:
            break
    return result


@router.get("/stacks/{stack_id}/detector-runs/{job_id}/summary")
def run_summary(
    stack_id: str,
    job_id: str,
    threshold: float = Query(0.4, ge=0.05, le=1),
    tile: str | None = None,
    db: Session = Depends(get_db),
):
    """Pending, committed and discarded proposal counts per tile for one run."""
    job, cfg = run_context(db, job_id, stack_id=stack_id)
    path = store(job)
    finished = job.status == "completed" and bool(path and path.is_file())
    try:
        index = results.ensure_index(job.id, path, cfg, wait=5.0) if finished else None
    except RuntimeError as exc:
        raise HTTPException(500, str(exc))
    data = results.summary(db, job_id, cfg, index, threshold, only_tile=tile)
    return dict(
        id=job.id, status=job.status, plane_id=cfg["plane_id"],
        ready=index is not None, preparing=finished and index is None, **data,
    )


@router.post("/detection-tiles/{tile_id}/detector-runs/{job_id}/commit")
def commit_tile(tile_id: str, job_id: str, body: TileBulk, db: Session = Depends(get_db)):
    """Commit the pending boxes centred on this tile as ordinary boxes."""
    tile = db.get(DetectionTile, tile_id)
    job, cfg = run_context(db, job_id, tile=tile)
    if tile.complete:
        raise HTTPException(409, "Tile is complete; reopen it before committing boxes")
    path = run_index(job, cfg)
    try:
        out = results.commit(
            db, job_id, cfg, path, body.threshold, only_tile=tile_id, expected_version=body.version
        )
    except results.StaleTile:
        raise HTTPException(409, "Tile changed. Reload the tile.")
    db.refresh(tile)
    return dict(**out, tile=_tile_dict(tile))


@router.post("/detection-tiles/{tile_id}/detector-runs/{job_id}/discard")
def discard_tile(tile_id: str, job_id: str, body: BulkScope, db: Session = Depends(get_db)):
    """Delete the pending proposals centred on this tile."""
    tile = db.get(DetectionTile, tile_id)
    job, cfg = run_context(db, job_id, tile=tile)
    path = run_index(job, cfg)
    out = results.discard(db, job_id, cfg, path, body.threshold, only_tile=tile_id)
    db.refresh(tile)
    return dict(**out, tile=_tile_dict(tile))


@router.post("/stacks/{stack_id}/detector-runs/{job_id}/commit")
def commit_stack(stack_id: str, job_id: str, body: BulkScope, db: Session = Depends(get_db)):
    """Commit every pending box of the run on all of its tiles. Complete tiles are skipped."""
    job, cfg = run_context(db, job_id, stack_id=stack_id)
    return results.commit(db, job_id, cfg, run_index(job, cfg), body.threshold)


@router.post("/stacks/{stack_id}/detector-runs/{job_id}/discard")
def discard_stack(stack_id: str, job_id: str, body: BulkScope, db: Session = Depends(get_db)):
    """Delete every pending proposal of the run at or above the threshold."""
    job, cfg = run_context(db, job_id, stack_id=stack_id)
    return results.discard(db, job_id, cfg, run_index(job, cfg), body.threshold)


@router.post("/stacks/{stack_id}/detector-runs/{job_id}/undo-commit")
def undo_stack_commit(stack_id: str, job_id: str, db: Session = Depends(get_db)):
    """Remove the boxes this run committed (still present, on tiles that are not complete)."""
    run_context(db, job_id, stack_id=stack_id)
    return results.undo_commit(db, job_id)


@router.delete("/stacks/{stack_id}/detector-runs/{job_id}")
def delete_stack_run(stack_id: str, job_id: str, remove_boxes: bool = False, db: Session = Depends(get_db)):
    """Delete the run, its proposals and its files. Optionally remove the boxes it committed."""
    job, cfg = run_context(db, job_id, stack_id=stack_id)
    return results.delete_run(db, deletable(db, job), cfg, remove_boxes, get_settings().storage_path("jobs"))


@router.post("/detection-tiles/{tile_id}/detector-runs/{job_id}/undo-commit")
def undo_tile_commit(tile_id: str, job_id: str, db: Session = Depends(get_db)):
    """Remove the boxes this run committed on this tile."""
    tile = db.get(DetectionTile, tile_id)
    run_context(db, job_id, tile=tile)
    if tile.complete:
        raise HTTPException(409, "Tile is complete; reopen it before removing boxes")
    out = results.undo_commit(db, job_id, only_tile=tile_id)
    db.refresh(tile)
    return dict(**out, tile=_tile_dict(tile))


class Decision(BaseModel):
    decision: Literal["accept", "reject"]
    version: int
    # Optional edited box; the proposal's own box is used when omitted. No soma point is needed.
    bounds: tuple[FiniteFloat, FiniteFloat, FiniteFloat, FiniteFloat] | None = None


@router.post("/detection-tiles/{tile_id}/detector-runs/{job_id}/{proposal}")
def review(
    tile_id: str,
    job_id: str,
    proposal: int,
    body: Decision,
    db: Session = Depends(get_db),
):
    tile = db.get(DetectionTile, tile_id)
    with connect(run_store(db, tile, job_id)) as conn:
        row = conn.execute(
            """select raw.x0,raw.y0,raw.x1,raw.y1 from spatial s cross join raw on raw.id=s.id
            where s.id=? and s.x0<? and s.x1>? and s.y0<? and s.y1>?""",
            (proposal, tile.x + tile.width, tile.x, tile.y + tile.height, tile.y),
        ).fetchone()
    if not row:
        raise HTTPException(404, "Proposal unavailable on this tile")
    existing = db.get(ProposalReview, (job_id, proposal))
    if existing:
        return dict(
            tile=_tile_dict(tile), owner=existing.tile_id, box_id=existing.box_id
        )
    boxes = json.loads(tile.boxes_json)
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
            raise HTTPException(
                422, "The box must be inside the slide and centred on the current tile"
            )
        ident = uuid.uuid4().hex
        # Stored exactly like a hand-drawn box; the target point is always the box centre.
        boxes.append(
            dict(
                id=ident,
                xyxy=[a, b, c, d],
                target_xy=[x, y],
                deleted=False,
                source_run=job_id,
                source_model=json.loads(db.get(Job, job_id).config_json).get("model_name") or "Model",
                proposal_id=proposal,
            )
        )
    changed = db.execute(
        update(DetectionTile)
        .where(
            DetectionTile.id == tile_id,
            DetectionTile.complete == False,
            DetectionTile.version == body.version,
        )
        .values(
            version=body.version + 1,
            boxes_json=json.dumps(boxes),
            updated_at=datetime.utcnow(),
        )
    )
    if not changed.rowcount:
        db.rollback()
        raise HTTPException(409, "Tile is complete or has changed. Reload the tile.")
    db.add(
        ProposalReview(job_id=job_id, proposal=proposal, tile_id=tile.id, box_id=ident)
    )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Proposal already reviewed. Reload the tile.")
    return dict(tile=_tile_dict(tile), owner=tile.id, box_id=ident)


class Training(BaseModel):
    family: DetectorFamily | None = None
    model_id: str
    tile_ids: list[str] = Field(default_factory=list)
    dataset_id: str | None = Field(default=None, pattern="^[a-f0-9]{64}$")
    name: str = Field(min_length=1, max_length=200)
    epochs: int = Field(default=3, ge=1, le=500)
    lr: float = Field(default=0.00002, gt=0, le=0.01)


def freeze_tiles(db, project_id, tile_ids):
    snapshot = []
    splits = {}
    slide_assignments = {}
    for ident in sorted(set(tile_ids)):
        t = db.get(DetectionTile, ident)
        if (
            not t
            or not t.complete
            or db.get(SourceStack, t.stack_id).project_id != project_id
        ):
            raise HTTPException(422, "Select completed project tiles")
        item = db.scalar(
            select(CascadeItem).where(
                CascadeItem.stack_id == t.stack_id, CascadeItem.kind == "settings"
            )
        )
        settings = json.loads(item.payload) if item else {}
        donor = settings.get("donor_id")
        split = settings.get("split", "train")
        if not donor or splits.setdefault(donor, split) != split:
            raise HTTPException(
                422, "Set a consistent split and donor identity in stack setup"
            )
        slide = str(Path(db.get(StackPlane, t.plane_id).absolute_path).resolve())
        if slide_assignments.setdefault(slide, (donor, split)) != (donor, split):
            raise HTTPException(
                422, "A slide appears under conflicting donors or splits"
            )
        neighbors = db.scalars(
            select(DetectionTile).where(
                DetectionTile.plane_id == t.plane_id,
                DetectionTile.x < t.x + t.width,
                DetectionTile.x + DetectionTile.width > t.x,
                DetectionTile.y < t.y + t.height,
                DetectionTile.y + DetectionTile.height > t.y,
            )
        )
        boxes = {}
        for neighbor in neighbors:
            for box in json.loads(neighbor.boxes_json):
                a, b, c, d = box["xyxy"]
                if (
                    not box.get("deleted")
                    and (neighbor.complete or box.get("source_run"))
                    and a < t.x + t.width
                    and b < t.y + t.height
                    and c > t.x
                    and d > t.y
                ):
                    boxes[box["id"]] = box["xyxy"]
        snapshot.append(
            dict(
                tile_id=t.id,
                version=t.version,
                rect=rect(t),
                donor=donor,
                split=split,
                slide=slide,
                boxes=list(boxes.values()),
            )
        )
    if not any(t["boxes"] and t["split"] == "train" for t in snapshot):
        raise HTTPException(
            422, "Include a training donor with reviewed positive boxes"
        )
    return snapshot


def snapshot_dir(project_id):
    return (
        get_settings().storage_path("simple_datasets") / project_id / "reviewed_tiles"
    )


@router.get("/projects/{project_id}/box-datasets")
def frozen_sets(project_id: str):
    return [
        dict(id=p.stem, created=p.stat().st_mtime)
        for p in sorted(
            snapshot_dir(project_id).glob("*.json"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
    ]


@router.post("/projects/{project_id}/box-detectors/train")
def train(
    project_id: str,
    body: Training,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    cfg = model_config(db, project_id, body.model_id, body.family)
    folder = snapshot_dir(project_id)
    if body.dataset_id and body.tile_ids:
        raise HTTPException(422, "Choose a frozen set or a new tile selection")
    if body.dataset_id:
        dataset_id = body.dataset_id
        path = folder / (dataset_id + ".json")
        if not path.is_file():
            raise HTTPException(404, "Frozen tile set unavailable")
        payload = path.read_bytes()
        if hashlib.sha256(payload).hexdigest() != dataset_id:
            raise HTTPException(409, "Frozen tile set integrity check failed")
        snapshot = json.loads(payload)
    else:
        snapshot = freeze_tiles(db, project_id, body.tile_ids)
        payload = json.dumps(snapshot, sort_keys=True).encode()
        dataset_id = hashlib.sha256(payload).hexdigest()
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / (dataset_id + ".json")
        if not path.exists():
            temp = folder / (uuid.uuid4().hex + ".tmp")
            temp.write_bytes(payload)
            temp.replace(path)
    cfg.update(
        dataset_id=dataset_id,
        action="cellfinder_train",
        snapshot=snapshot,
        name=body.name,
        epochs=body.epochs,
        lr=body.lr,
    )
    return submit(db, project_id, user, cfg, "train")


@router.get("/detection-tiles/{tile_id}/box-validation/{model_id}/{side}")
def validation(
    tile_id: str,
    model_id: str,
    side: Literal["parent", "child"],
    db: Session = Depends(get_db),
):
    if model_id in PRETRAINED:
        return []
    tile = db.get(DetectionTile, tile_id)
    model_config(db, db.get(SourceStack, tile.stack_id).project_id, model_id)
    model = db.get(ModelRegistry, model_id)
    metrics = json.loads(model.metrics_json or "{}")
    path = Path(metrics.get("validation_path", Path(model.checkpoint_path).parent)) / side / (tile.id + ".json")
    return (
        json.loads(path.read_text()) if model.parent_model_id and path.is_file() else []
    )
