"""Stage-one detector registry, inference and immutable proposal review."""

import json
import hashlib
import sqlite3
import uuid
from contextlib import closing
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, FiniteFloat
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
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
from annotator_platform.services.jobs import create_and_submit_job, refresh_job_status
from .routes import authorize_request
from .simple_flow import _tile_dict

router = APIRouter(dependencies=[Depends(authorize_request)])
FAMILY = "cellfinder-v1.2"


def root():
    configured = get_settings().astroseg.detector_model_root
    if not configured:
        raise HTTPException(
            422,
            "Configure astroseg.detector_model_root to register cluster checkpoints",
        )
    return Path(configured).resolve()


def submit(db, project_id, user, config, kind):
    worker = Path(__file__).resolve().parents[1] / "workers" / "detector_job.py"
    config.update(runtime=str(root() / "runtime-v12"), family=FAMILY)
    job = create_and_submit_job(
        db,
        project_id=project_id,
        kind=kind,
        user_id=user.id,
        config=config,
        command=["python", str(worker), "--job-dir", "."],
    )
    return {"id": job.id, "status": job.status, "error": job.error_message}


@router.get("/projects/{project_id}/box-detectors")
def registry(project_id: str, db: Session = Depends(get_db)):
    for pending in db.scalars(
        select(Job).where(
            Job.project_id == project_id,
            Job.kind == "train",
            Job.status.in_(["queued", "running"]),
        )
    ):
        if json.loads(pending.config_json).get("family") == FAMILY:
            refresh_job_status(db, pending)
    models = db.scalars(
        select(ModelRegistry).where(
            ModelRegistry.project_id == project_id, ModelRegistry.architecture == FAMILY
        )
    )
    return dict(
        models=[
            dict(
                id=m.id,
                name=m.name,
                parent=m.parent_model_id,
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
        dict(action="register", name=body.name, checkpoint=str(path)),
        "train",
    )


class Run(BaseModel):
    model_id: str
    scope: Literal["tile", "plane"] = "tile"


def model_config(db, project_id, ident):
    model = db.get(ModelRegistry, ident)
    if not model or model.project_id != project_id or model.architecture != FAMILY:
        raise HTTPException(422, "Choose a registered project detector")
    return dict(
        checkpoint=model.checkpoint_path,
        model_id=model.id,
        model_name=model.name,
        sha256=json.loads(model.metrics_json).get("sha256"),
    )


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
    config = model_config(db, project, body.model_id)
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
                    ) if not b.get("deleted")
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


class Decision(BaseModel):
    decision: Literal["accept", "reject"]
    version: int
    bounds: tuple[FiniteFloat, FiniteFloat, FiniteFloat, FiniteFloat] | None = None
    soma: tuple[FiniteFloat, FiniteFloat] | None = None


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
            "select id from spatial where id=? and x0<? and x1>? and y0<? and y1>?",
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
        if not body.bounds or not body.soma:
            raise HTTPException(422, "Select the soma inside the final astrocyte box")
        a, b, c, d = body.bounds
        x, y = body.soma
        plane = db.get(StackPlane, tile.plane_id)
        if not (
            0 <= a < c <= plane.width
            and 0 <= b < d <= plane.height
            and a <= x <= c
            and b <= y <= d
            and tile.x <= x <= tile.x + tile.width
            and tile.y <= y <= tile.y + tile.height
        ):
            raise HTTPException(
                422, "Click the soma inside both the box and the current tile"
            )
        ident = uuid.uuid4().hex
        boxes.append(
            dict(
                id=ident,
                xyxy=body.bounds,
                target_xy=body.soma,
                source_run=job_id,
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
        .values(version=body.version + 1, boxes_json=json.dumps(boxes))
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
        get_settings().storage_root / "simple_datasets" / project_id / "reviewed_tiles"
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
    cfg = model_config(db, project_id, body.model_id)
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
    tile = db.get(DetectionTile, tile_id)
    model_config(db, db.get(SourceStack, tile.stack_id).project_id, model_id)
    model = db.get(ModelRegistry, model_id)
    path = Path(model.checkpoint_path).parent / side / (tile.id + ".json")
    return (
        json.loads(path.read_text()) if model.parent_model_id and path.is_file() else []
    )
