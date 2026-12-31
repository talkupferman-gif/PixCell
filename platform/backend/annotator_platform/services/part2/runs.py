"""Part-2 proposal runs: keep predictions separate from human .npy masks."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from annotator_platform.db.models import Job, JobStatus
from annotator_platform.db.simple_flow import CellSet
from annotator_platform.services.cell_export import fork_cell_folder, mask_file, store_mask
from annotator_platform.services.job_monitor import monitor_fields
from annotator_platform.services.jobs import create_and_submit_job, refresh_job_status
from annotator_platform.services.masks import dump_mask_npy, load_mask_npy
from annotator_platform.services.part2 import registry


def _worker() -> Path:
    return Path(__file__).resolve().parents[2] / "workers" / "part2_job.py"


def is_part2_run(cfg: dict[str, Any]) -> bool:
    return cfg.get("stage") == "part2" and cfg.get("action") == "part2_segment"


def start_run(
    db: Session,
    project_id: str,
    user,
    *,
    model_id: str,
    cell_ids: list[str],
    scope: str = "cell",
) -> dict[str, Any]:
    cfg = registry.model_runtime_config(db, model_id)
    cells = []
    for cell_id in cell_ids:
        cell = db.get(CellSet, cell_id)
        if not cell or cell.project_id != project_id:
            raise LookupError("Cell unavailable")
        cells.append(dict(id=cell.id, path=cell.path, crop_size=cell.crop_size))
    if not cells:
        raise ValueError("No cells selected")
    cfg.update(action="part2_segment", stage="part2", scope=scope, cells=cells, project_id=project_id)
    job = create_and_submit_job(
        db,
        project_id=project_id,
        kind="predict",
        user_id=user.id,
        config=cfg,
        command=["python", str(_worker()), "--job-dir", "."],
    )
    return dict(id=job.id, status=job.status, scope=scope, cell_count=len(cells))


def run_status(db: Session, run_id: str) -> dict[str, Any]:
    job = db.get(Job, run_id)
    if not job:
        raise LookupError("Run unavailable")
    cfg = json.loads(job.config_json or "{}")
    if not is_part2_run(cfg):
        raise LookupError("Not a Part-2 run")
    job = refresh_job_status(db, job)
    payload = dict(id=job.id, status=job.status, error=job.error_message, progress=float(job.progress or 0.0))
    payload.update(monitor_fields(db, job, refresh=False))
    return payload


def proposal_path(job: Job, cell_id: str, plane: str) -> Path:
    return Path(job.output_path) / "proposals" / cell_id / f"{plane}.npy"


def list_cell_runs(db: Session, cell_id: str) -> list[dict[str, Any]]:
    cell = db.get(CellSet, cell_id)
    if not cell:
        raise LookupError("Cell unavailable")
    rows = []
    for job in db.scalars(select(Job).where(Job.project_id == cell.project_id).order_by(Job.created_at.desc())):
        cfg = json.loads(job.config_json or "{}")
        if not is_part2_run(cfg):
            continue
        ids = {row["id"] for row in cfg.get("cells") or []}
        if cell_id not in ids:
            continue
        job = refresh_job_status(db, job)
        review = (cfg.get("_reviews") or {}).get(cell_id)
        rows.append(
            dict(
                id=job.id,
                name=cfg.get("model_name"),
                status=job.status,
                created_at=job.created_at.isoformat() if job.created_at else None,
                review=review,
            )
        )
    return rows


def accept_proposal(db: Session, cell_id: str, run_id: str, plane: str) -> dict[str, Any]:
    cell = db.get(CellSet, cell_id)
    job = db.get(Job, run_id)
    if not cell or not job:
        raise LookupError("Proposal unavailable")
    if cell.complete:
        raise RuntimeError("Cell is complete; reopen before accepting a proposal")
    cfg = json.loads(job.config_json or "{}")
    if not is_part2_run(cfg) or job.project_id != cell.project_id:
        raise LookupError("Proposal unavailable")
    job = refresh_job_status(db, job)
    path = proposal_path(job, cell_id, plane)
    if job.status != JobStatus.completed or not path.is_file():
        raise RuntimeError("The run has not finished")
    mask = load_mask_npy(path)
    fork_cell_folder(cell)
    meta = json.loads(cell.meta_json or "{}")
    folder = Path(cell.path)
    if (folder / "meta.json").is_file():
        meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    from annotator_platform.config import get_settings

    data = dump_mask_npy(mask)
    if get_settings().storage.six_folder_layout:
        store_mask(folder, meta, plane, data)
        cell.meta_json = json.dumps(meta)
    else:
        dest = folder / "mask" / f"{plane}.npy"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        cell.meta_json = json.dumps(meta)
    reviews = cfg.setdefault("_reviews", {})
    reviews[cell_id] = "accepted"
    job.config_json = json.dumps(cfg)
    db.commit()
    return dict(ok=True, cell_id=cell_id, plane=plane, review="accepted")


def reject_proposal(db: Session, cell_id: str, run_id: str) -> dict[str, Any]:
    cell = db.get(CellSet, cell_id)
    job = db.get(Job, run_id)
    if not cell or not job:
        raise LookupError("Proposal unavailable")
    cfg = json.loads(job.config_json or "{}")
    if not is_part2_run(cfg):
        raise LookupError("Proposal unavailable")
    reviews = cfg.setdefault("_reviews", {})
    reviews[cell_id] = "rejected"
    job.config_json = json.dumps(cfg)
    db.commit()
    return dict(ok=True, cell_id=cell_id, review="rejected")
