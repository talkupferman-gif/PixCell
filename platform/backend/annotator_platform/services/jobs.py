from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from annotator_platform.config import get_settings
from annotator_platform.services.detector_catalog import DETECTOR_ARCHITECTURES
from annotator_platform.db.models import Job, JobStatus, ModelRegistry, SuggestionSet
from annotator_platform.scheduler.base import get_scheduler

MISSING_COMPLETION = "Scheduler finished without a validated worker completion marker"
ACTIVE_JOB_STATUSES = frozenset({JobStatus.waiting, JobStatus.queued, JobStatus.running})


def create_and_submit_job(
    db: Session,
    *,
    project_id: str,
    kind: str,
    config: dict[str, Any],
    user_id: str,
    command: list[str],
    resources: dict[str, Any] | None = None,
) -> Job:
    settings = get_settings()
    resources = dict(resources or {})
    # Default predict/train: GPU when the scheduler has gres. Callers may pass
    # cpu_only/force_cpu (e.g. Part-1 GPU-queue fallback after 10s pending).
    if resources.get("cpu_only") or config.get("force_cpu"):
        config = {**config, "force_cpu": True}
        resources["cpu_only"] = True
        resources["gres"] = ""
    elif kind == "train" and settings.scheduler.default_gres:
        config = {**config, "require_cuda": True}
    job = Job(
        project_id=project_id,
        kind=kind,
        status=JobStatus.waiting,
        config_json=json.dumps(config),
        created_by=user_id,
    )
    db.add(job)
    db.commit()
    db.refresh(job)

    parent = settings.storage_path("jobs")
    if kind == "train" and config.get("action") != "register":
        if config.get("stage") == "part1":
            from annotator_platform.services.part1.paths import train_part1_root

            label = config.get("train_label") or job.id
            parent = train_part1_root()
            workdir = parent / label
        elif config.get("stage") == "part2":
            from annotator_platform.services.part2.paths import train_part2_root

            label = config.get("train_label") or job.id
            parent = train_part2_root()
            workdir = parent / label
        elif settings.storage.six_folder_layout:
            parent = settings.storage_root.parent / "train"
            workdir = parent / job.id
        else:
            workdir = parent / job.id
    else:
        workdir = parent / job.id
    workdir.mkdir(parents=True, exist_ok=True)
    (workdir / "config.json").write_text(json.dumps(config, indent=2), encoding="utf-8")

    import sys

    executable = settings.scheduler.python_env or sys.executable
    if Path(executable).is_dir():
        executable = str(Path(executable) / "bin" / "python")
    command = [executable, *command[1:]]
    scheduler = get_scheduler()
    try:
        result = scheduler.submit(job.id, command, workdir, resources or {})
    except Exception as exc:
        job.status = JobStatus.failed
        job.error_message = str(exc)
        db.commit()
        return job
    job.scheduler_id = result.scheduler_id
    job.log_path = result.log_path
    job.output_path = str(workdir / "output")
    job.status = JobStatus.queued
    job.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(job)
    return job


def _refresh_job_status(db: Session, job: Job) -> Job:
    if job.status in {JobStatus.completed, JobStatus.canceled}:
        return job
    if not job.scheduler_id:
        return job
    workdir = Path(job.output_path).parent if job.output_path else None
    ready = workdir and (workdir / "done").is_file() and (workdir / "result.json").is_file()
    if job.status == JobStatus.failed and not (ready and job.error_message == MISSING_COMPLETION):
        # Slurm accounting sometimes becomes visible before the worker traceback.
        if job.error_message == "Scheduler reported failed" and workdir and (workdir / "error").is_file():
            job.error_message = (workdir / "error").read_text(encoding="utf-8")[-4000:]
            db.commit()
        return job
    if ready:
        try:
            result = json.loads((workdir / "result.json").read_text())
            existing = json.loads(job.config_json)
            if not existing.get("_result_registered"):
                if result["kind"] == "train":
                    # Part-1 fine-tunes wait for explicit Save / Discard in the Train UI.
                    if existing.get("stage") in {"part1", "part2"} and existing.get("defer_publish"):
                        summary = {
                            "architecture": result.get("architecture"),
                            "metrics": result.get("metrics"),
                            "checkpoint": result.get("checkpoint"),
                            "name_hint": existing.get("name"),
                            "train_label": existing.get("train_label"),
                            "hyperparameters": existing.get("hyperparameters"),
                        }
                        if workdir:
                            (workdir / "summary.json").write_text(
                                json.dumps(summary, indent=2), encoding="utf-8"
                            )
                        existing["_result_registered"] = True
                        job.config_json = json.dumps(existing)
                    else:
                        checkpoint = Path(result["checkpoint"]).resolve()
                        metrics = dict(result.get("metrics") or {})
                        settings = get_settings()
                        if settings.storage.six_folder_layout and checkpoint.is_relative_to(workdir.resolve()):
                            import shutil
                            import os
                            model_dir = Path(settings.astroseg.detector_model_root) / "published" / job.id
                            model_dir.mkdir(parents=True, exist_ok=True)
                            published = model_dir / checkpoint.name
                            temp = model_dir / (checkpoint.name + ".tmp")
                            shutil.copy2(checkpoint, temp)
                            os.replace(temp, published)
                            metrics["validation_path"] = str(checkpoint.parent)
                            checkpoint = published
                        register_model(
                            db,
                            name=result["name"],
                            checkpoint_path=str(checkpoint),
                            project_id=job.project_id,
                            snapshot_id=result.get("snapshot_id"),
                            architecture=result["architecture"],
                            parent_model_id=result.get("parent_model_id"),
                            metrics=metrics,
                        )
                elif result["kind"] == "predict":
                    attach_suggestions(
                        db,
                        stack_id=result["stack_id"],
                        model_id=result["model_id"],
                        path=result["path"],
                        job_id=job.id,
                    )
                elif result["kind"] == "predict_regions":
                    for path in result["paths"]:
                        attach_suggestions(
                            db,
                            stack_id=result["stack_id"],
                            model_id=result["model_id"],
                            path=path,
                            job_id=job.id,
                        )
                elif result["kind"] in {"dataset", "pseudo_labels", "cascade_predict", "part2_predict"}:
                    pass
                else:
                    raise ValueError("Unknown result kind")
                existing["_result_registered"] = True
                job.config_json = json.dumps(existing)
            job.status = JobStatus.completed
            job.progress = 1.0
            job.error_message = None
        except Exception as exc:
            job.status = JobStatus.failed
            job.error_message = "Invalid worker result: " + str(exc)
        job.finished_at = datetime.utcnow()
    elif workdir and (workdir / "error").is_file():
        job.status = JobStatus.failed
        job.error_message = (workdir / "error").read_text(encoding="utf-8")[:4000]
        job.finished_at = datetime.utcnow()
    else:
        st = get_scheduler().status(job.scheduler_id)
        if st in {"queued", "running"}:
            job.status = JobStatus(st)
            if workdir and st == "running":
                progress_path = workdir / "progress.json"
                if progress_path.is_file():
                    try:
                        payload = json.loads(progress_path.read_text(encoding="utf-8"))
                        if payload.get("fraction") is not None:
                            job.progress = float(payload["fraction"])
                    except (OSError, ValueError, TypeError, json.JSONDecodeError):
                        pass
        elif st in {"failed", "canceled"}:
            job.status = JobStatus.failed if st == "failed" else JobStatus.canceled
            job.error_message = "Scheduler reported " + st
            job.finished_at = datetime.utcnow()
        elif st == "completed":
            # Slurm accounting can report success before EMS directory caches
            # on the API node show the worker's validated result.
            now = datetime.utcnow()
            config = json.loads(job.config_json)
            first_seen = config.get("_scheduler_completed_at")
            if first_seen is None:
                config["_scheduler_completed_at"] = now.isoformat()
                job.config_json = json.dumps(config)
            elif (now - datetime.fromisoformat(first_seen)).total_seconds() >= 60:
                job.status = JobStatus.failed
                job.error_message = MISSING_COMPLETION
                job.finished_at = now
    job.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(job)
    return job


def cancel_job(db: Session, job: Job) -> Job:
    if job.status not in ACTIVE_JOB_STATUSES:
        return job
    if job.scheduler_id:
        get_scheduler().cancel(job.scheduler_id)
    job.status = JobStatus.canceled
    job.finished_at = datetime.utcnow()
    job.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(job)
    return job


def register_model(
    db: Session,
    *,
    name: str,
    checkpoint_path: str,
    project_id: str | None = None,
    parent_model_id: str | None = None,
    snapshot_id: str | None = None,
    architecture: str = "volume",
    metrics: dict | None = None,
    grade_policy: dict | None = None,
) -> ModelRegistry:
    model = ModelRegistry(
        project_id=project_id,
        name=name,
        architecture=architecture,
        checkpoint_format=architecture if architecture in DETECTOR_ARCHITECTURES else "astroseg-volume-v1",
        checkpoint_path=checkpoint_path,
        parent_model_id=parent_model_id,
        snapshot_id=snapshot_id,
        metrics_json=json.dumps(metrics or {}),
        grade_policy_json=json.dumps(grade_policy or {}),
    )
    db.add(model)
    db.flush()
    db.refresh(model)
    return model


def attach_suggestions(
    db: Session,
    *,
    stack_id: str,
    model_id: str,
    path: str,
    job_id: str | None = None,
) -> SuggestionSet:
    s = SuggestionSet(stack_id=stack_id, model_id=model_id, path=path, job_id=job_id)
    db.add(s)
    db.flush()
    db.refresh(s)
    return s


def refresh_job_status(db, job):
    from .locking import stack_lock

    with stack_lock("job:" + job.id):
        db.expire(job)
        return _refresh_job_status(db, job)
