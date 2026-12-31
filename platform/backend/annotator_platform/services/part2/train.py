"""Part-2 fine-tune: start, poll summary, save or discard."""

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
from annotator_platform.db.models import Job, JobStatus, SourceStack
from annotator_platform.db.simple_flow import CellSet
from annotator_platform.services.cell_export import mask_file
from annotator_platform.services.job_monitor import monitor_fields
from annotator_platform.services.jobs import create_and_submit_job, refresh_job_status
from annotator_platform.services.part2 import registry
from annotator_platform.services.part2.hyperparams import merge, schema
from annotator_platform.services.part2.paths import dated_train_label, train_part2_root, validate_model_name


def _worker() -> Path:
    return Path(__file__).resolve().parents[2] / "workers" / "part2_job.py"


def complete_cells(db: Session, project_id: str) -> list[dict[str, Any]]:
    rows = []
    stacks = {
        s.id: s
        for s in db.scalars(select(SourceStack).where(SourceStack.project_id == project_id))
    }
    for cell in db.scalars(
        select(CellSet).where(CellSet.project_id == project_id, CellSet.complete == True)  # noqa: E712
    ):
        folder = Path(cell.path)
        meta = json.loads(cell.meta_json or "{}")
        if (folder / "meta.json").is_file():
            meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
        if not mask_file(folder, meta, "000").is_file():
            continue
        stack = stacks.get(cell.source_stack_id or "")
        donor = None
        if stack:
            item = db.scalar(
                select(CascadeItem).where(CascadeItem.stack_id == stack.id, CascadeItem.kind == "settings")
            )
            if item:
                try:
                    donor = json.loads(item.payload or "{}").get("donor_id") or None
                except json.JSONDecodeError:
                    donor = None
        rows.append(
            dict(
                id=cell.id,
                label=cell.label or cell.id[:10],
                path=str(folder),
                stack_id=cell.source_stack_id,
                stack_name=stack.name if stack else None,
                donor_id=donor,
            )
        )
    return rows


def freeze_cells(cells: list[dict[str, Any]], selected: list[str], *, val_fraction: float, seed: int) -> dict[str, Any]:
    chosen = [row for row in cells if row["id"] in set(selected)]
    if not chosen:
        raise ValueError("Select at least one completed cell with a center .npy mask")
    donors = sorted({row["donor_id"] for row in chosen if row.get("donor_id")})
    rng_seed = int(seed)
    import random

    rng = random.Random(rng_seed)
    split_basis = "cell"
    assignment: dict[str, str] = {}
    if donors:
        split_basis = "donor"
        shuffled = list(donors)
        rng.shuffle(shuffled)
        n_val = max(1, int(round(len(shuffled) * val_fraction))) if len(shuffled) > 1 else 0
        val_donors = set(shuffled[:n_val])
        for row in chosen:
            assignment[row["id"]] = "val" if row.get("donor_id") in val_donors else "train"
        if not any(v == "train" for v in assignment.values()):
            assignment[chosen[0]["id"]] = "train"
    else:
        ids = [row["id"] for row in chosen]
        rng.shuffle(ids)
        n_val = max(1, int(round(len(ids) * val_fraction))) if len(ids) > 1 else 0
        val_ids = set(ids[:n_val])
        for ident in ids:
            assignment[ident] = "val" if ident in val_ids else "train"
    records = []
    for row in chosen:
        records.append({**row, "split": assignment[row["id"]]})
    return dict(
        split_basis=split_basis,
        donor_split_verified=split_basis == "donor",
        seed=rng_seed,
        cells=records,
    )


def start_train(
    db: Session,
    project_id: str,
    user,
    *,
    model_id: str,
    cell_ids: list[str],
    hyperparameters: dict[str, Any] | None = None,
    name_hint: str | None = None,
) -> dict[str, Any]:
    parent = registry.get_model(db, model_id)
    hp = merge(hyperparameters)
    snapshot = freeze_cells(
        complete_cells(db, project_id),
        cell_ids,
        val_fraction=float(hp["val_fraction"]),
        seed=int(hp["seed"]),
    )
    payload = json.dumps(snapshot, sort_keys=True).encode()
    dataset_id = hashlib.sha256(payload).hexdigest()
    folder = get_settings().storage_path("simple_datasets") / project_id / "reviewed_cells"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{dataset_id}.json"
    if not path.exists():
        tmp = folder / f"{uuid.uuid4().hex}.tmp"
        tmp.write_bytes(payload)
        tmp.replace(path)
    cfg = registry.model_runtime_config(db, parent.id)
    label = name_hint or parent.name
    train_label = dated_train_label(label)
    cfg.update(
        action="part2_train",
        stage="part2",
        defer_publish=True,
        dataset_id=dataset_id,
        snapshot=snapshot,
        name=label,
        train_label=train_label,
        hyperparameters=hp,
        epochs=int(hp["epochs"]),
        lr=float(hp["lr"]),
        seed=int(hp["seed"]),
    )
    job = create_and_submit_job(
        db,
        project_id=project_id,
        kind="train",
        user_id=user.id,
        config=cfg,
        command=["python", str(_worker()), "--job-dir", "."],
    )
    return dict(id=job.id, status=job.status, train_label=train_label, hyperparameters=hp, schema=schema())


def train_status(db: Session, train_id: str) -> dict[str, Any]:
    job = db.get(Job, train_id)
    if not job:
        raise LookupError("Training run unavailable")
    cfg = json.loads(job.config_json or "{}")
    if cfg.get("action") != "part2_train" or cfg.get("stage") != "part2":
        raise LookupError("Not a Part-2 training run")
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
        log_tail = Path(job.log_path).read_text(encoding="utf-8", errors="replace")[-4000:]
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
    return payload


def save_train(db: Session, train_id: str, name: str) -> dict[str, Any]:
    name = validate_model_name(name)
    status = train_status(db, train_id)
    if status["status"] not in {JobStatus.completed, "completed"}:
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
        workdir = Path(job.output_path).parent
        result = json.loads((workdir / "result.json").read_text(encoding="utf-8"))
        checkpoint = Path(result["checkpoint"])
        summary = {**summary, **result}
    if not checkpoint.is_file():
        raise RuntimeError("Trained checkpoint missing")
    metrics = dict(summary.get("metrics") or {})
    metrics.setdefault("dataset_type", "real-tissue")
    model = registry.publish_overwrite(
        db,
        name=name,
        checkpoint=checkpoint,
        parent_model_id=cfg.get("model_id"),
        metrics=metrics,
        train_dir=f"train/part2/{cfg.get('train_label')}",
        config=cfg.get("hyperparameters"),
    )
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
    if cfg.get("action") != "part2_train" or cfg.get("stage") != "part2":
        raise LookupError("Not a Part-2 training run")
    if cfg.get("_published"):
        raise RuntimeError("Already saved; cannot discard")
    workdir = Path(job.output_path).parent if job.output_path else None
    label = cfg.get("train_label")
    if workdir and workdir.is_dir():
        shutil.rmtree(workdir, ignore_errors=True)
    if label:
        dated = train_part2_root() / label
        if dated.is_dir():
            shutil.rmtree(dated, ignore_errors=True)
    cfg["_discarded"] = True
    job.config_json = json.dumps(cfg)
    job.status = JobStatus.canceled
    db.commit()
    return dict(id=train_id, discarded=True)
