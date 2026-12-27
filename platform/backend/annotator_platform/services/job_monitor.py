"""Cluster job details, live progress, and useful log lines for the UI."""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from annotator_platform.db.models import Job, JobStatus
from annotator_platform.scheduler.base import empty_cluster_details, get_scheduler
from annotator_platform.services.jobs import refresh_job_status

EPOCH_LINE = re.compile(
    r"epoch\s*=\s*(\d+)(?:.*?windows\s*=\s*(\d+))?(?:.*?last_loss\s*=\s*([0-9.]+))?",
    re.IGNORECASE,
)
ACTIVE = {JobStatus.waiting, JobStatus.queued, JobStatus.running}
_CLUSTER_CACHE: dict[str, dict[str, Any]] = {}


def job_status_value(job: Job) -> str:
    return job.status.value if isinstance(job.status, JobStatus) else str(job.status or "")


def format_elapsed(start: datetime | None, end: datetime | None = None) -> str | None:
    if not start:
        return None
    seconds = max(0, int(((end or datetime.utcnow()) - start).total_seconds()))
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def _tail_lines(path: Path, limit: int = 40) -> list[str]:
    if not path.is_file():
        return []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    lines = [line.rstrip() for line in text.splitlines() if line.strip()]
    return lines[-limit:]


def useful_log_lines(job: Job, workdir: Path | None) -> list[str]:
    collected: list[str] = []
    paths: list[Path] = []
    if job.log_path:
        paths.append(Path(job.log_path))
    if workdir:
        paths.extend([workdir / "logs" / "train.log", workdir / "job.log"])
    seen: set[str] = set()
    for path in paths:
        key = str(path)
        if key in seen:
            continue
        seen.add(key)
        collected.extend(_tail_lines(path))
    useful = [
        line
        for line in collected
        if re.search(r"epoch|window|loss|error|traceback|cuda|progress|scoring|eval", line, re.I)
    ]
    chosen = useful[-12:] if useful else collected[-8:]
    # Preserve order while dropping exact duplicates from job.log + train.log.
    out: list[str] = []
    for line in chosen:
        if line not in out:
            out.append(line)
    return out[-12:]


def parse_log_progress(lines: list[str], epochs: int | None) -> dict[str, Any]:
    epoch = None
    windows = None
    last_loss = None
    for line in lines:
        match = EPOCH_LINE.search(line)
        if match:
            epoch = int(match.group(1))
            if match.group(2):
                windows = int(match.group(2))
            if match.group(3):
                last_loss = float(match.group(3))
            continue
        try:
            payload = json.loads(line)
        except ValueError:
            payload = None
        if isinstance(payload, dict) and payload.get("epoch") is not None:
            epoch = int(payload["epoch"])
            if payload.get("train_loss") is not None:
                last_loss = float(payload["train_loss"])
    fraction = None
    if epoch and epochs:
        fraction = max(0.0, min(1.0, epoch / float(epochs)))
    return dict(
        epoch=epoch,
        epochs=epochs,
        windows_done=windows,
        windows_total=windows,
        last_loss=last_loss,
        fraction=fraction,
        phase="training" if epoch else None,
    )


def read_progress(job: Job, cfg: dict[str, Any], workdir: Path | None, log_lines: list[str]) -> dict[str, Any]:
    status = job_status_value(job)
    epochs = cfg.get("epochs")
    if epochs is None and isinstance(cfg.get("hyperparameters"), dict):
        epochs = cfg["hyperparameters"].get("epochs")
    if epochs is None and isinstance(cfg.get("config"), dict):
        epochs = cfg["config"].get("epochs")
    try:
        epochs = int(epochs) if epochs is not None else None
    except (TypeError, ValueError):
        epochs = None

    detail = dict(
        fraction=float(job.progress or 0.0),
        phase=status or "waiting",
        epoch=None,
        epochs=epochs,
        windows_done=0,
        windows_total=0,
        last_loss=None,
    )
    if status == "completed":
        detail["fraction"] = 1.0
        detail["phase"] = "completed"
    payload = _read_json(workdir / "progress.json") if workdir else None
    if payload:
        if payload.get("fraction") is not None:
            detail["fraction"] = max(0.0, min(1.0, float(payload["fraction"])))
        if payload.get("phase"):
            detail["phase"] = str(payload["phase"])
        if payload.get("epoch") is not None:
            detail["epoch"] = int(payload["epoch"])
        if payload.get("epochs") is not None:
            detail["epochs"] = int(payload["epochs"])
        if payload.get("done") is not None:
            detail["windows_done"] = int(payload["done"])
        if payload.get("total") is not None:
            detail["windows_total"] = int(payload["total"])
        if payload.get("last_loss") is not None:
            detail["last_loss"] = float(payload["last_loss"])
    else:
        parsed = parse_log_progress(log_lines, epochs)
        for key in ("epoch", "epochs", "windows_done", "windows_total", "last_loss", "phase"):
            if parsed.get(key) is not None:
                detail[key] = parsed[key]
        if parsed.get("fraction") is not None and status == "running":
            detail["fraction"] = parsed["fraction"]
    if status in {"waiting", "queued"}:
        detail["fraction"] = 0.0
        detail["phase"] = status
    return detail


def cluster_for_job(job: Job) -> dict[str, Any]:
    status = job_status_value(job)
    fallback = empty_cluster_details(
        job_num=job.scheduler_id,
        state=status.upper() if status else None,
        time=format_elapsed(job.created_at, job.finished_at),
    )
    if not job.scheduler_id:
        return fallback
    cached = _CLUSTER_CACHE.get(job.scheduler_id)
    active = job.status in ACTIVE if isinstance(job.status, JobStatus) else status in {"waiting", "queued", "running"}
    if cached and not active:
        return cached
    try:
        details = get_scheduler().details(job.scheduler_id)
    except Exception:
        return cached or fallback
    if not details.get("time"):
        details["time"] = fallback["time"]
    if not details.get("job_num"):
        details["job_num"] = job.scheduler_id
    if not details.get("state"):
        details["state"] = fallback["state"]
    if details.get("job_num") or details.get("state") or details.get("node"):
        _CLUSTER_CACHE[job.scheduler_id] = details
        return details
    return cached or fallback


def monitor_fields(db: Session, job: Job, *, refresh: bool = True) -> dict[str, Any]:
    if refresh:
        job = refresh_job_status(db, job)
    cfg = json.loads(job.config_json or "{}")
    workdir = Path(job.output_path).parent if job.output_path else None
    log_lines = useful_log_lines(job, workdir)
    progress = read_progress(job, cfg, workdir, log_lines)
    return dict(
        cluster=cluster_for_job(job),
        progress_detail=progress,
        log_lines=log_lines,
        created_at=job.created_at.isoformat() if job.created_at else None,
        finished_at=job.finished_at.isoformat() if job.finished_at else None,
        scheduler_id=job.scheduler_id,
    )
