"""Part-1 fine-tune: start, poll summary, save (overwrite) or discard."""

from __future__ import annotations

import hashlib
import json
import shutil
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from annotator_platform.config import get_settings
from annotator_platform.db.cascade import CascadeItem
from annotator_platform.db.models import Job, JobStatus, SourceStack, StackPlane, User
from annotator_platform.db.simple_flow import CellSet, DetectionTile
from annotator_platform.services.object_classes import skip_quality_zero
from annotator_platform.services.job_monitor import monitor_fields
from annotator_platform.services.jobs import create_and_submit_job, refresh_job_status
from annotator_platform.services.part1 import registry
from annotator_platform.services.part1.hyperparams import merge_hyperparameters, schema_for_family
from annotator_platform.services.part1.paths import train_part1_root, dated_train_label, validate_model_name


def _worker() -> Path:
    return Path(__file__).resolve().parents[2] / "workers" / "detector_job.py"


def _rect(tile: DetectionTile) -> list[float]:
    return [tile.x, tile.y, tile.width, tile.height]


def complete_tile_ids(db: Session, project_id: str) -> list[str]:
    return [row["id"] for row in complete_tiles(db, project_id)]


def complete_tiles(db: Session, project_id: str) -> list[dict[str, Any]]:
    """Complete project tiles with human-readable labels and box counts for the Train UI."""
    stacks = {
        s.id: s
        for s in db.scalars(select(SourceStack).where(SourceStack.project_id == project_id))
    }
    planes = {
        p.id: p
        for p in db.scalars(
            select(StackPlane).where(StackPlane.stack_id.in_(list(stacks) or ["__none__"]))
        )
    }
    rows: list[dict[str, Any]] = []
    for tile in db.scalars(
        select(DetectionTile)
        .where(DetectionTile.complete == True)  # noqa: E712
        .order_by(DetectionTile.stack_id, DetectionTile.plane_id, DetectionTile.row, DetectionTile.col)
    ):
        stack = stacks.get(tile.stack_id)
        if not stack:
            continue
        plane = planes.get(tile.plane_id)
        plane_label = (plane.filename if plane and plane.filename else None) or (
            f"z={plane.z_um}" if plane and plane.z_um is not None else tile.plane_id[:8]
        )
        boxes = json.loads(tile.boxes_json or "[]")
        box_count = sum(1 for b in boxes if not b.get("deleted"))
        label = f"{stack.name} · {plane_label} · tile ({tile.col},{tile.row})"
        rows.append(
            dict(
                id=tile.id,
                label=label,
                box_count=box_count,
                stack_id=tile.stack_id,
                stack_name=stack.name,
                plane_id=tile.plane_id,
                plane_label=plane_label,
                col=tile.col,
                row=tile.row,
            )
        )
    return rows


def quality_zero_box_ids(db: Session, project_id: str | None = None) -> set[str]:
    skip: set[str] = set()
    query = select(CellSet)
    if project_id:
        query = query.where(CellSet.project_id == project_id)
    for row in db.scalars(query):
        meta = json.loads(row.meta_json or "{}")
        if skip_quality_zero(meta.get("quality_rating")):
            box_id = (meta.get("source") or {}).get("box_id")
            if box_id:
                skip.add(str(box_id))
    return skip


def freeze_tiles(db: Session, project_id: str, tile_ids: list[str], *, val_fraction: float, seed: int) -> list[dict]:
    """Build a training snapshot. Prefer donor splits; else seeded tile-level split."""
    import random

    rng = random.Random(seed)
    snapshot = []
    skip_ids = quality_zero_box_ids(db, project_id)
    donors: dict[str, str] = {}
    slide_assignments: dict[str, tuple[str, str]] = {}
    has_donor_meta = False

    for ident in sorted(set(tile_ids)):
        t = db.get(DetectionTile, ident)
        if not t or not t.complete:
            raise ValueError(f"Tile {ident} is not a complete project tile")
        stack = db.get(SourceStack, t.stack_id)
        if not stack or stack.project_id != project_id:
            raise ValueError(f"Tile {ident} is not in this project")
        item = db.scalar(
            select(CascadeItem).where(CascadeItem.stack_id == t.stack_id, CascadeItem.kind == "settings")
        )
        settings = json.loads(item.payload) if item else {}
        donor = settings.get("donor_id")
        split = settings.get("split")
        if donor and split in {"train", "val", "test"}:
            has_donor_meta = True
            if donors.setdefault(donor, split) != split:
                raise ValueError("Set a consistent split and donor identity in stack setup")
        else:
            donor = donor or f"tile:{t.id}"
            split = "train"  # assigned below if no donor meta
        plane = db.get(StackPlane, t.plane_id)
        if not plane or not plane.absolute_path:
            raise ValueError(f"Slide missing for tile {ident}")
        slide = str(Path(plane.absolute_path).resolve())
        if has_donor_meta and slide_assignments.setdefault(slide, (donor, split)) != (donor, split):
            raise ValueError("A slide appears under conflicting donors or splits")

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
            for box in json.loads(neighbor.boxes_json or "[]"):
                a, b, c, d = box["xyxy"]
                if (
                    not box.get("deleted")
                    and a < t.x + t.width
                    and b < t.y + t.height
                    and c > t.x
                    and d > t.y
                ):
                    boxes[box["id"]] = box
        packed = [row for row in boxes.values() if row.get("id") not in skip_ids]
        snapshot.append(
            dict(
                tile_id=t.id,
                version=t.version,
                rect=_rect(t),
                donor=donor,
                split=split if has_donor_meta else "pending",
                slide=slide,
                boxes=[row["xyxy"] for row in packed],
                classes=[
                    1 if str(row.get("object_class") or "") == "fragment" else 0
                    for row in packed
                ],
            )
        )

    if not has_donor_meta:
        # Seeded tile-level split
        order = list(range(len(snapshot)))
        rng.shuffle(order)
        n_val = max(1, int(round(len(snapshot) * val_fraction))) if len(snapshot) > 1 else 0
        val_idx = set(order[:n_val])
        for i, row in enumerate(snapshot):
            row["split"] = "val" if i in val_idx else "train"

    if not any(t["boxes"] and t["split"] == "train" for t in snapshot):
        raise ValueError("Include training tiles with reviewed positive boxes")
    return snapshot


def start_train(
    db: Session,
    *,
    project_id: str,
    user: User,
    parent_model_id: str,
    tile_ids: list[str],
    hyperparameters: dict[str, Any] | None = None,
    name_hint: str | None = None,
) -> dict[str, Any]:
    parent = registry.get_model(db, parent_model_id)
    family = parent.architecture
    hp = merge_hyperparameters(family, hyperparameters)
    snapshot = freeze_tiles(
        db, project_id, tile_ids, val_fraction=float(hp["val_fraction"]), seed=int(hp["seed"])
    )
    payload = json.dumps(snapshot, sort_keys=True).encode()
    dataset_id = hashlib.sha256(payload).hexdigest()
    folder = get_settings().storage_path("simple_datasets") / project_id / "reviewed_tiles"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{dataset_id}.json"
    if not path.exists():
        tmp = folder / f"{uuid.uuid4().hex}.tmp"
        tmp.write_bytes(payload)
        tmp.replace(path)

    cfg = registry.model_runtime_config(db, parent_model_id)
    label = name_hint or parent.name
    train_label = dated_train_label(label)
    cfg.update(
        action="cellfinder_train",
        stage="part1",
        defer_publish=True,
        dataset_id=dataset_id,
        snapshot=snapshot,
        name=label,
        train_label=train_label,
        hyperparameters=hp,
        epochs=int(hp["epochs"]),
        lr=float(hp["lr"]),
        batch_size=int(hp["batch_size"]),
        imgsz=int(hp["imgsz"]),
        weight_decay=float(hp["weight_decay"]),
        patience=int(hp["patience"]),
        workers=int(hp["workers"]),
        seed=int(hp["seed"]),
        augment=bool(hp["augment"]),
        augment_flip=bool(hp["augment_flip"]),
        augment_rot90=bool(hp["augment_rot90"]),
        augment_scale=bool(hp["augment_scale"]),
        augment_brightness=bool(hp["augment_brightness"]),
    )
    job = create_and_submit_job(
        db,
        project_id=project_id,
        kind="train",
        user_id=user.id,
        config=cfg,
        command=["python", str(_worker()), "--job-dir", "."],
    )
    return {
        "id": job.id,
        "status": job.status,
        "train_label": train_label,
        "error": job.error_message,
        "hyperparameters": hp,
        "schema": schema_for_family(family),
    }


def train_status(db: Session, train_id: str) -> dict[str, Any]:
    job = db.get(Job, train_id)
    if not job:
        raise LookupError("Training run unavailable")
    cfg = json.loads(job.config_json or "{}")
    if cfg.get("action") != "cellfinder_train" or cfg.get("stage") != "part1":
        raise LookupError("Not a Part-1 training run")
    job = refresh_job_status(db, job)
    workdir = Path(job.output_path).parent if job.output_path else None
    summary = None
    if workdir and (workdir / "summary.json").is_file():
        summary = json.loads((workdir / "summary.json").read_text(encoding="utf-8"))
    elif workdir and (workdir / "result.json").is_file() and job.status == JobStatus.completed:
        result = json.loads((workdir / "result.json").read_text(encoding="utf-8"))
        summary = {
            "architecture": result.get("architecture"),
            "metrics": result.get("metrics"),
            "checkpoint": result.get("checkpoint"),
            "name_hint": cfg.get("name"),
            "train_label": cfg.get("train_label"),
            "hyperparameters": cfg.get("hyperparameters"),
            "finished_at": datetime.utcnow().isoformat() + "Z",
        }
        (workdir / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    log_tail = ""
    if job.log_path and Path(job.log_path).is_file():
        text = Path(job.log_path).read_text(encoding="utf-8", errors="replace")
        log_tail = text[-4000:]
    payload = dict(
        id=job.id,
        status=job.status,
        error=job.error_message,
        summary=summary,
        log_tail=log_tail,
        train_label=cfg.get("train_label"),
        parent_id=cfg.get("model_id"),
        parent_name=cfg.get("model_name"),
        defer_publish=bool(cfg.get("defer_publish")),
        published=bool(cfg.get("_published")),
        discarded=bool(cfg.get("_discarded")),
        progress=float(job.progress or 0.0),
    )
    payload.update(monitor_fields(db, job, refresh=False))
    if payload.get("progress_detail", {}).get("fraction") is not None:
        payload["progress"] = payload["progress_detail"]["fraction"]
    return payload


def save_train(db: Session, train_id: str, name: str) -> dict[str, Any]:
    name = validate_model_name(name)
    status = train_status(db, train_id)
    if status["status"] != JobStatus.completed and status["status"] != "completed":
        raise RuntimeError("Training has not finished")
    if status.get("discarded"):
        raise RuntimeError("This training run was discarded")
    if status.get("published"):
        raise RuntimeError("Already saved")
    job = db.get(Job, train_id)
    cfg = json.loads(job.config_json or "{}")
    summary = status["summary"] or {}
    checkpoint = Path(summary.get("checkpoint") or "")
    if not checkpoint.is_file():
        # fall back to result.json
        workdir = Path(job.output_path).parent
        result = json.loads((workdir / "result.json").read_text(encoding="utf-8"))
        checkpoint = Path(result["checkpoint"])
        summary = {**summary, **result}
    if not checkpoint.is_file():
        raise RuntimeError("Trained checkpoint missing")
    metrics = dict(summary.get("metrics") or {})
    metrics.setdefault("dataset_type", "synthetic")
    model = registry.publish_overwrite(
        db,
        name=name,
        family=cfg["family"],
        checkpoint=checkpoint,
        parent_model_id=cfg.get("model_id"),
        metrics=metrics,
        train_dir=f"train/part1/{cfg.get('train_label')}",
        config=cfg.get("hyperparameters"),
    )
    # Clean temp logs/checkpoints under the train workspace but keep summary
    workdir = Path(job.output_path).parent if job.output_path else None
    if workdir and workdir.is_dir():
        for sub in ("logs", "checkpoints", "output"):
            target = workdir / sub if sub != "output" else Path(job.output_path)
            if target and target.is_dir() and target.resolve() != workdir.resolve():
                # keep summary.json and result.json at workdir / output
                pass
        # Remove bulky checkpoint copies under output except leave a pointer in summary
        for heavy in Path(job.output_path).glob("*"):
            if heavy.suffix in {".pt", ".pth"} and heavy.name != "kept.flag":
                # weights already copied to models/part1
                try:
                    heavy.unlink()
                except OSError:
                    pass
        logs = workdir / "logs"
        if logs.is_dir():
            shutil.rmtree(logs, ignore_errors=True)
    cfg["_published"] = True
    cfg["published_name"] = name
    cfg["published_model_id"] = model.id
    job.config_json = json.dumps(cfg)
    db.commit()
    return dict(id=model.id, name=model.name, checkpoint=model.checkpoint_path)


def discard_train(db: Session, train_id: str) -> dict[str, Any]:
    job = db.get(Job, train_id)
    if not job:
        raise LookupError("Training run unavailable")
    cfg = json.loads(job.config_json or "{}")
    if cfg.get("action") != "cellfinder_train" or cfg.get("stage") != "part1":
        raise LookupError("Not a Part-1 training run")
    if cfg.get("_published"):
        raise RuntimeError("Already saved; cannot discard")
    workdir = Path(job.output_path).parent if job.output_path else None
    label = cfg.get("train_label")
    if workdir and workdir.is_dir():
        shutil.rmtree(workdir, ignore_errors=True)
    # Also remove dated train folder if separate
    if label:
        dated = train_part1_root() / label
        if dated.is_dir():
            shutil.rmtree(dated, ignore_errors=True)
    cfg["_discarded"] = True
    job.config_json = json.dumps(cfg)
    job.status = JobStatus.canceled
    db.commit()
    return dict(id=train_id, discarded=True)
