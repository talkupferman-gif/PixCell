"""Global Part-1 model registry (filesystem + ModelRegistry rows)."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from annotator_platform.config import get_settings
from annotator_platform.db.models import Job, JobStatus, ModelRegistry
from annotator_platform.db.simple_flow import DetectionTile
from annotator_platform.services.detector_catalog import (
    ALL_FAMILIES,
    CHECKPOINT_NAMES,
    COCO_SEEDS,
    LABELS,
    PRETRAINED,
)
from annotator_platform.services.part1.paths import (
    model_dir,
    models_part1_root,
    models_part2_root,
    seed_runtime_root,
    validate_model_name,
)
from annotator_platform.services import detector_results as results

STAGE = "part1"
GLOBAL_PROJECT = None  # project_id NULL = app-global


def _digest(path: Path) -> str:
    with path.open("rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest()


def _metrics(model: ModelRegistry) -> dict[str, Any]:
    try:
        return json.loads(model.metrics_json or "{}")
    except json.JSONDecodeError:
        return {}


def is_part1(model: ModelRegistry) -> bool:
    meta = _metrics(model)
    if meta.get("deleted"):
        return False
    if meta.get("stage") == STAGE:
        return True
    return model.architecture in PRETRAINED


def is_seed(model: ModelRegistry) -> bool:
    return bool(_metrics(model).get("seed"))


def family_listing() -> list[dict[str, Any]]:
    runtime = seed_runtime_root()
    rows = []
    for family in ALL_FAMILIES:
        seed = PRETRAINED[family]
        installed = bool(runtime and (runtime / seed[1]).is_file())
        rows.append(
            dict(
                id=family,
                label=LABELS[family],
                coco_seed=family in COCO_SEEDS,
                seed_installed=installed,
                fine_tunable=True,
            )
        )
    return rows


def ensure_seed_models(db: Session) -> None:
    runtime = seed_runtime_root()
    if not runtime or not runtime.is_dir():
        return
    pending = []
    for family, (name, filename) in PRETRAINED.items():
        path = runtime / filename
        if not path.is_file():
            continue
        # Honor soft-deleted seeds (and avoid duplicate families): any seed row for
        # this architecture means do not insert another, even if the id differs.
        existing_seed = False
        for row in db.scalars(select(ModelRegistry).where(ModelRegistry.architecture == family)):
            if _metrics(row).get("seed"):
                existing_seed = True
                break
        if existing_seed:
            continue
        sha = _digest(path)
        ident = str(uuid.uuid5(uuid.NAMESPACE_URL, f"pixcell/part1/seed/{family}/{sha}"))
        if db.get(ModelRegistry, ident) is not None:
            continue
        pending.append(
            dict(
                id=ident,
                project_id=GLOBAL_PROJECT,
                name=name,
                architecture=family,
                checkpoint_format=family,
                checkpoint_path=str(path),
                metrics_json=json.dumps(
                    dict(sha256=sha, seed=True, stage=STAGE, family=family, finetunable=True)
                ),
            )
        )
    if pending:
        db.execute(insert(ModelRegistry).values(pending).on_conflict_do_nothing(index_elements=["id"]))
        db.commit()


def ensure_published_models(db: Session) -> None:
    """Register filesystem models under models/part1/ that are not yet in the DB."""
    root = models_part1_root()
    if not root.is_dir():
        return
    for folder in sorted(p for p in root.iterdir() if p.is_dir()):
        manifest_path = folder / "manifest.json"
        weights = _find_weights(folder)
        if not weights:
            continue
        name = folder.name
        existing = db.scalars(
            select(ModelRegistry).where(ModelRegistry.name == name, ModelRegistry.project_id.is_(None))
        ).first()
        if existing and is_part1(existing) and not _metrics(existing).get("deleted"):
            continue
        manifest = {}
        if manifest_path.is_file():
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                manifest = {}
        family = manifest.get("family") or _guess_family(weights)
        sha = manifest.get("weights_sha256") or _digest(weights)
        ident = str(uuid.uuid5(uuid.NAMESPACE_URL, f"pixcell/part1/published/{name}/{sha}"))
        if db.get(ModelRegistry, ident):
            continue
        metrics = dict(
            sha256=sha,
            seed=False,
            stage=STAGE,
            family=family,
            finetunable=True,
            last_metrics=_read_last_metrics(folder),
        )
        db.add(
            ModelRegistry(
                id=ident,
                project_id=GLOBAL_PROJECT,
                name=name,
                architecture=family,
                checkpoint_format=family,
                checkpoint_path=str(weights),
                metrics_json=json.dumps(metrics),
            )
        )
    db.commit()


def _find_weights(folder: Path) -> Path | None:
    for name in ("yolo11.pt", "yolov5.pt", "rtdetr.pt", "rfdetr.pth", "weights.pt", "model.pt"):
        candidate = folder / name
        if candidate.is_file():
            return candidate
    pts = sorted(folder.glob("*.pt")) + sorted(folder.glob("*.pth"))
    return pts[0] if pts else None


def _guess_family(weights: Path) -> str:
    n = weights.name.lower()
    for family, filename in CHECKPOINT_NAMES.items():
        if n == filename.lower() or family.replace("-", "") in n.replace("-", ""):
            return family
    return "yolo11"


def _read_last_metrics(folder: Path) -> dict[str, Any]:
    path = folder / "last_metrics.json"
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}


def _safe_history_label(label: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", (label or "save").strip())[:80]
    return safe or "save"


def _append_metrics_history(
    dest: Path,
    *,
    name: str,
    family: str,
    parent_model_id: str | None,
    metrics: dict[str, Any],
    last_metrics: dict[str, Any],
    train_dir: str | None,
    config: dict[str, Any] | None,
    sha: str,
    replaced: bool,
) -> Path:
    """Keep every Save as an immutable record next to the published model."""
    history_dir = dest / "history"
    history_dir.mkdir(parents=True, exist_ok=True)
    train_label = Path(str(train_dir)).name if train_dir else ""
    stamp = datetime.utcnow().strftime("%Y-%m-%dT%H%M%S")
    safe = _safe_history_label(train_label or name)
    path = history_dir / f"{stamp}_{safe}.json"
    suffix = 2
    while path.exists():
        path = history_dir / f"{stamp}_{safe}-{suffix}.json"
        suffix += 1
    record = dict(
        saved_at_utc=datetime.utcnow().isoformat() + "Z",
        name=name,
        family=family,
        parent_model_id=parent_model_id,
        train_dir=train_dir,
        train_label=train_label,
        dataset_id=metrics.get("dataset_id") or metrics.get("frozen_dataset_snapshot_id"),
        dataset_type=last_metrics.get("dataset_type"),
        weights_sha256=sha,
        replaced_in_place=replaced,
        hyperparameters=config or {},
        metrics=last_metrics,
    )
    path.write_text(json.dumps(record, indent=2), encoding="utf-8")
    return path


def list_model_history(db: Session, model_id: str) -> dict[str, Any]:
    model = get_model(db, model_id)
    meta = _metrics(model)
    folder = models_part1_root() / model.name
    latest = meta.get("last_metrics") or _read_last_metrics(folder)
    history: list[dict[str, Any]] = []
    hist_dir = folder / "history"
    if hist_dir.is_dir() and not meta.get("seed"):
        for path in sorted(hist_dir.glob("*.json")):
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if isinstance(payload, dict):
                payload.setdefault("file", path.name)
                history.append(payload)
    return dict(
        id=model.id,
        name=model.name,
        parent=model.parent_model_id,
        seed=bool(meta.get("seed")),
        latest=latest,
        history=history,
    )


def _prefer_model(a: ModelRegistry, b: ModelRegistry) -> ModelRegistry:
    """Prefer global (project_id NULL), then newer created_at."""
    a_global = a.project_id is None
    b_global = b.project_id is None
    if a_global != b_global:
        return a if a_global else b
    a_ts = a.created_at or datetime.min
    b_ts = b.created_at or datetime.min
    return a if a_ts >= b_ts else b


def list_models(db: Session, *, stage: str = STAGE) -> dict[str, Any]:
    if stage == "part2":
        root = models_part2_root()
        root.mkdir(parents=True, exist_ok=True)
        return dict(stage="part2", families=[], models=[], message="Part 2 models are not available yet.")
    ensure_seed_models(db)
    ensure_published_models(db)
    chosen: dict[tuple[str, str], ModelRegistry] = {}
    for m in db.scalars(select(ModelRegistry).order_by(ModelRegistry.created_at.desc())):
        if not is_part1(m):
            continue
        if _is_legacy_cellfinder(m):
            continue
        meta = _metrics(m)
        if meta.get("seed"):
            key = ("seed", m.architecture or m.name)
        else:
            key = ("pub", m.name)
        prev = chosen.get(key)
        chosen[key] = m if prev is None else _prefer_model(prev, m)
    models = []
    for m in sorted(
        chosen.values(),
        key=lambda row: (0 if _metrics(row).get("seed") else 1, (row.name or "").lower()),
    ):
        meta = _metrics(m)
        models.append(
            dict(
                id=m.id,
                name=m.name,
                architecture=m.architecture,
                label=LABELS.get(m.architecture, m.architecture),
                seed=bool(meta.get("seed")),
                finetunable=bool(meta.get("finetunable", True)),
                coco_seed=m.architecture in COCO_SEEDS and bool(meta.get("seed")),
                metrics=meta.get("last_metrics")
                or {k: v for k, v in meta.items() if k not in {"deleted", "sha256"}},
                checkpoint_path=m.checkpoint_path,
                parent=m.parent_model_id,
            )
        )
    return dict(stage=STAGE, families=family_listing(), models=models)


def get_model(db: Session, model_id: str) -> ModelRegistry:
    model = db.get(ModelRegistry, model_id)
    if not model or not is_part1(model):
        raise LookupError("Model unavailable")
    return model


def model_runtime_config(db: Session, model_id: str) -> dict[str, Any]:
    model = get_model(db, model_id)
    meta = _metrics(model)
    settings = get_settings()
    runtime_root = settings.astroseg.detector_runtime_root or settings.astroseg.detector_model_root
    if not runtime_root:
        raise RuntimeError("Configure astroseg.detector_model_root / detector_runtime_root")
    return dict(
        checkpoint=model.checkpoint_path,
        model_id=model.id,
        model_name=model.name,
        sha256=meta.get("sha256"),
        family=model.architecture,
        runtime=str(Path(runtime_root) / "whole-cell-v1"),
        stage=STAGE,
    )


def publish_overwrite(
    db: Session,
    *,
    name: str,
    family: str,
    checkpoint: Path,
    parent_model_id: str | None,
    metrics: dict[str, Any],
    train_dir: str | None,
    config: dict[str, Any] | None = None,
) -> ModelRegistry:
    """Save (or replace) published weights under models/part1/<name>/."""
    name = validate_model_name(name)
    dest = model_dir(name)
    dest.mkdir(parents=True, exist_ok=True)
    weights_name = CHECKPOINT_NAMES.get(family, checkpoint.name)
    target = dest / weights_name
    replaced = target.is_file() or any(dest.glob("*.pt")) or any(dest.glob("*.pth"))
    tmp = dest / (weights_name + ".tmp")
    shutil.copy2(checkpoint, tmp)
    tmp.replace(target)
    # Remove other weight files so the folder has a single active checkpoint.
    for extra in list(dest.glob("*.pt")) + list(dest.glob("*.pth")):
        if extra.resolve() != target.resolve():
            extra.unlink(missing_ok=True)
    sha = _digest(target)
    last_metrics = {
        "dataset_type": metrics.get("dataset_type", "synthetic"),
        "metrics": {k: v for k, v in metrics.items() if k != "dataset_type"},
        "updated_at_utc": datetime.utcnow().isoformat() + "Z",
    }
    (dest / "last_metrics.json").write_text(json.dumps(last_metrics, indent=2), encoding="utf-8")
    _append_metrics_history(
        dest,
        name=name,
        family=family,
        parent_model_id=parent_model_id,
        metrics=metrics,
        last_metrics=last_metrics,
        train_dir=train_dir,
        config=config,
        sha=sha,
        replaced=replaced,
    )
    manifest = {
        "model_id": name,
        "stage": STAGE,
        "family": family,
        "parent_checkpoint": parent_model_id,
        "weights_file": weights_name,
        "weights_sha256": sha,
        "frozen_dataset_snapshot_id": metrics.get("frozen_dataset_snapshot_id"),
        "donor_split_verified": bool(metrics.get("donor_split_verified")),
        "git_commit": metrics.get("git_commit"),
        "training_run_dir": train_dir,
        "config_yaml": "config.yaml",
        "created_at_utc": datetime.utcnow().isoformat() + "Z",
        "replaced_in_place": replaced,
        "validation": last_metrics,
    }
    if config:
        (dest / "config.yaml").write_text(json.dumps(config, indent=2), encoding="utf-8")
    (dest / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    # Tombstone previous registry rows with this name (global).
    for old in db.scalars(select(ModelRegistry).where(ModelRegistry.name == name)):
        meta = _metrics(old)
        if meta.get("stage") == STAGE or old.architecture in PRETRAINED:
            meta["deleted"] = True
            old.metrics_json = json.dumps(meta)

    ident = str(uuid.uuid5(uuid.NAMESPACE_URL, f"pixcell/part1/published/{name}/{sha}"))
    row = db.get(ModelRegistry, ident)
    payload = dict(
        id=ident,
        project_id=GLOBAL_PROJECT,
        name=name,
        architecture=family,
        checkpoint_format=family,
        checkpoint_path=str(target),
        parent_model_id=parent_model_id,
        metrics_json=json.dumps(
            dict(sha256=sha, seed=False, stage=STAGE, family=family, finetunable=True, last_metrics=last_metrics)
        ),
    )
    if row:
        for key, value in payload.items():
            if key != "id":
                setattr(row, key, value)
    else:
        row = ModelRegistry(**payload)
        db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _is_legacy_cellfinder(model: ModelRegistry) -> bool:
    name = (model.name or "").lower()
    arch = (model.architecture or "").lower()
    return "cellfinder" in name or "cellfinder" in arch


def delete_model(db: Session, model_id: str, *, remove_boxes: bool = True) -> dict[str, Any]:
    """Delete a Part-1 model globally: weights (if user-published), runs, and boxes."""
    model = db.get(ModelRegistry, model_id)
    if model is None:
        raise LookupError("Model unavailable")
    # Legacy CellFinder rows are not Part-1 seeds/families but must still be deletable.
    if not is_part1(model) and not _is_legacy_cellfinder(model):
        raise LookupError("Model unavailable")
    meta = _metrics(model)
    if meta.get("deleted"):
        return dict(runs=0, removed=0, kept=0, weights_deleted=False, already_deleted=True)

    name = model.name
    seed = bool(meta.get("seed"))
    # All predict jobs that used this model
    jobs = []
    for job in db.scalars(select(Job).where(Job.kind == "predict")):
        cfg = json.loads(job.config_json or "{}")
        if cfg.get("stage") == STAGE and (
            cfg.get("model_id") == model.id or cfg.get("model_name") == name
        ):
            if job.status in {JobStatus.waiting, JobStatus.queued, JobStatus.running}:
                raise RuntimeError("Cancel or wait for active runs before deleting this model")
            jobs.append((job, cfg))

    out = dict(runs=0, removed=0, kept=0, weights_deleted=False, seed=seed)
    jobs_root = get_settings().storage_path("jobs")
    for job, cfg in jobs:
        done = results.delete_run(db, job, cfg, remove_boxes, jobs_root)
        out["runs"] += 1
        out["removed"] += done.get("removed", 0)
        out["kept"] += done.get("kept", 0)

    # Also strip committed boxes that still reference this model name / id
    if remove_boxes:
        out["boxes_stripped"] = _strip_boxes_for_model(db, model)

    # Never delete shared runtime seed checkpoints — only published models/part1/<name>/.
    folder = models_part1_root() / name
    if folder.is_dir() and not seed:
        shutil.rmtree(folder, ignore_errors=True)
        out["weights_deleted"] = True

    meta["deleted"] = True
    model.metrics_json = json.dumps(meta)
    db.commit()
    return out


def _strip_boxes_for_model(db: Session, model: ModelRegistry) -> int:
    removed = 0
    for tile in db.scalars(select(DetectionTile)):
        boxes = json.loads(tile.boxes_json or "[]")
        kept = []
        changed = False
        for box in boxes:
            if box.get("source_model") == model.name or box.get("source_model_id") == model.id:
                changed = True
                removed += 1
                continue
            kept.append(box)
        if changed:
            tile.boxes_json = json.dumps(kept)
            tile.updated_at = datetime.utcnow()
    # Drop proposal reviews for deleted runs already handled; clear orphan reviews for model jobs
    db.commit()
    return removed
