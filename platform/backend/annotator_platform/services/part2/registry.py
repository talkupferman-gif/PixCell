"""Global Part-2 Cellpose-SAM registry."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from annotator_platform.db.models import ModelRegistry
from annotator_platform.services.part1.paths import models_part2_root, validate_model_name
from annotator_platform.services.part2.paths import model_dir, seed_runtime_root

STAGE = "part2"
FAMILY = "cellpose-sam"
SEED_NAME = "cpsam"
WEIGHTS_NAME = "cpsam"
MIN_WEIGHT_BYTES = 1_000_000
BUILTIN_SEEDS = ("cpsam", "cpsam_v2")
PLACEHOLDER_MARKERS = (
    b"cpsam-seed-placeholder",
    b"pixcell-part2-stub-checkpoint",
    b"pixcell-part2-trained",
)


def _digest_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


_DIGEST_CACHE: dict[tuple[str, int, int], str] = {}


def _digest(path: Path) -> str:
    stat = path.stat()
    key = (str(path.resolve()), int(stat.st_mtime_ns), int(stat.st_size))
    cached = _DIGEST_CACHE.get(key)
    if cached:
        return cached
    with path.open("rb") as fh:
        digest = hashlib.file_digest(fh, "sha256").hexdigest()
    _DIGEST_CACHE[key] = digest
    return digest


def _metrics(model: ModelRegistry) -> dict[str, Any]:
    try:
        return json.loads(model.metrics_json or "{}")
    except json.JSONDecodeError:
        return {}


def is_part2(model: ModelRegistry) -> bool:
    meta = _metrics(model)
    if meta.get("deleted"):
        return False
    return meta.get("stage") == STAGE or model.architecture == FAMILY


def is_seed(model: ModelRegistry) -> bool:
    return bool(_metrics(model).get("seed"))


def family_listing() -> list[dict[str, Any]]:
    runtime = seed_runtime_root()
    installed = bool(runtime and runtime.is_dir())
    return [
        dict(
            id=FAMILY,
            label="Cellpose-SAM",
            seed_installed=installed,
            fine_tunable=True,
        )
    ]


def _usable_weights(path: Path) -> bool:
    try:
        if not path.is_file() or path.stat().st_size < MIN_WEIGHT_BYTES:
            return False
        with path.open("rb") as fh:
            head = fh.read(64)
    except OSError:
        return False
    return not any(head.startswith(marker) for marker in PLACEHOLDER_MARKERS)


def _cellpose_models_dir() -> Path:
    configured = os.environ.get("CELLPOSE_LOCAL_MODELS_PATH", "").strip()
    if configured:
        return Path(configured)
    return Path.home() / ".cellpose" / "models"


def _cached_seed_weights() -> Path | None:
    root = _cellpose_models_dir()
    for name in BUILTIN_SEEDS:
        candidate = root / name
        if _usable_weights(candidate):
            return candidate
    return None


def _seed_checkpoint() -> tuple[Path, str]:
    runtime = seed_runtime_root()
    if runtime:
        for name in (WEIGHTS_NAME, "cpsam_v2", "cpsam.pt", "cpsam.pth"):
            candidate = runtime / name
            if _usable_weights(candidate):
                return candidate, _digest(candidate)
    root = models_part2_root()
    root.mkdir(parents=True, exist_ok=True)
    stub = root / SEED_NAME / WEIGHTS_NAME
    stub.parent.mkdir(parents=True, exist_ok=True)
    if _usable_weights(stub):
        return stub, _digest(stub)
    cached = _cached_seed_weights()
    if cached is not None:
        return cached, _digest(cached)
    if not stub.is_file():
        stub.write_bytes(b"cpsam-seed-placeholder")
        manifest = {
            "model_id": SEED_NAME,
            "stage": STAGE,
            "family": FAMILY,
            "parent_checkpoint": None,
            "weights_file": WEIGHTS_NAME,
            "weights_sha256": _digest(stub),
            "created_at_utc": datetime.utcnow().isoformat() + "Z",
            "seed": True,
        }
        (stub.parent / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return stub, _digest(stub)


def _refresh_seed_row(row: ModelRegistry, path: Path, sha: str) -> None:
    meta = _metrics(row)
    current = Path(row.checkpoint_path) if row.checkpoint_path else None
    if current and _usable_weights(current) and str(current) == str(path) and meta.get("sha256") == sha:
        return
    if current and _usable_weights(current) and not _usable_weights(path):
        return
    row.checkpoint_path = str(path)
    meta.update(sha256=sha, seed=True, stage=STAGE, family=FAMILY, finetunable=True)
    row.metrics_json = json.dumps(meta)


def ensure_seed_models(db: Session) -> None:
    path, sha = _seed_checkpoint()
    existing = None
    for row in db.scalars(select(ModelRegistry).where(ModelRegistry.architecture == FAMILY)):
        if _metrics(row).get("seed"):
            existing = row
            break
    if existing is not None:
        _refresh_seed_row(existing, path, sha)
        db.commit()
        return
    ident = str(uuid.uuid5(uuid.NAMESPACE_URL, f"pixcell/part2/seed/{FAMILY}/{sha}"))
    if db.get(ModelRegistry, ident) is not None:
        return
    db.add(
        ModelRegistry(
            id=ident,
            project_id=None,
            name=SEED_NAME,
            architecture=FAMILY,
            checkpoint_format=FAMILY,
            checkpoint_path=str(path),
            metrics_json=json.dumps(
                dict(sha256=sha, seed=True, stage=STAGE, family=FAMILY, finetunable=True)
            ),
        )
    )
    db.commit()


def ensure_published_models(db: Session) -> None:
    root = models_part2_root()
    if not root.is_dir():
        return
    for folder in sorted(p for p in root.iterdir() if p.is_dir()):
        if folder.name == SEED_NAME:
            continue
        weights = folder / WEIGHTS_NAME
        if not weights.is_file():
            extras = sorted(folder.glob("cpsam*"))
            weights = extras[0] if extras else None
        if not weights or not Path(weights).is_file():
            continue
        name = folder.name
        existing = db.scalars(
            select(ModelRegistry).where(ModelRegistry.name == name, ModelRegistry.project_id.is_(None))
        ).first()
        if existing and is_part2(existing) and not _metrics(existing).get("deleted"):
            continue
        sha = _digest(Path(weights))
        ident = str(uuid.uuid5(uuid.NAMESPACE_URL, f"pixcell/part2/published/{name}/{sha}"))
        if db.get(ModelRegistry, ident):
            continue
        last = {}
        last_path = folder / "last_metrics.json"
        if last_path.is_file():
            try:
                last = json.loads(last_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                last = {}
        db.add(
            ModelRegistry(
                id=ident,
                project_id=None,
                name=name,
                architecture=FAMILY,
                checkpoint_format=FAMILY,
                checkpoint_path=str(weights),
                metrics_json=json.dumps(
                    dict(sha256=sha, seed=False, stage=STAGE, family=FAMILY, finetunable=True, last_metrics=last)
                ),
            )
        )
    db.commit()


def list_models(db: Session) -> dict[str, Any]:
    ensure_seed_models(db)
    ensure_published_models(db)
    models = []
    seen: set[str] = set()
    for model in db.scalars(select(ModelRegistry).order_by(ModelRegistry.created_at.desc())):
        if not is_part2(model):
            continue
        meta = _metrics(model)
        key = model.name
        if key in seen:
            continue
        seen.add(key)
        models.append(
            dict(
                id=model.id,
                name=model.name,
                architecture=model.architecture,
                label="Cellpose-SAM",
                seed=bool(meta.get("seed")),
                finetunable=True,
                parent=model.parent_model_id,
                metrics=meta.get("last_metrics") or meta,
                checkpoint_path=model.checkpoint_path,
            )
        )
    models.sort(key=lambda row: (not row["seed"], row["name"]))
    return dict(stage=STAGE, families=family_listing(), models=models)


def get_model(db: Session, model_id: str) -> ModelRegistry:
    model = db.get(ModelRegistry, model_id)
    if not model or not is_part2(model):
        raise LookupError("Model unavailable")
    return model


def model_runtime_config(db: Session, model_id: str) -> dict[str, Any]:
    model = get_model(db, model_id)
    meta = _metrics(model)
    runtime = seed_runtime_root()
    checkpoint = model.checkpoint_path
    if is_seed(model):
        ensure_seed_models(db)
        model = get_model(db, model_id)
        meta = _metrics(model)
        checkpoint = model.checkpoint_path
        current = Path(checkpoint) if checkpoint else None
        if current is None or not _usable_weights(current):
            path, sha = _seed_checkpoint()
            checkpoint = str(path)
            meta = {**meta, "sha256": sha}
    return dict(
        checkpoint=checkpoint,
        model_id=model.id,
        model_name=model.name,
        sha256=meta.get("sha256"),
        family=FAMILY,
        runtime=str(runtime) if runtime else "",
        stage=STAGE,
    )


def list_model_history(db: Session, model_id: str) -> dict[str, Any]:
    model = get_model(db, model_id)
    meta = _metrics(model)
    folder = Path(model.checkpoint_path).parent
    history = []
    history_dir = folder / "history"
    if history_dir.is_dir():
        for path in sorted(history_dir.glob("*.json")):
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                continue
            if isinstance(payload, dict):
                payload.setdefault("file", path.name)
                history.append(payload)
    latest = None
    last_path = folder / "last_metrics.json"
    if last_path.is_file():
        try:
            latest = json.loads(last_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            latest = None
    return dict(
        id=model.id,
        name=model.name,
        parent=model.parent_model_id,
        seed=bool(meta.get("seed")),
        latest=latest,
        history=history,
    )


def publish_overwrite(
    db: Session,
    *,
    name: str,
    checkpoint: Path,
    parent_model_id: str | None,
    metrics: dict[str, Any],
    train_dir: str | None,
    config: dict[str, Any] | None = None,
) -> ModelRegistry:
    name = validate_model_name(name)
    dest = model_dir(name)
    dest.mkdir(parents=True, exist_ok=True)
    target = dest / WEIGHTS_NAME
    replaced = target.is_file()
    tmp = dest / (WEIGHTS_NAME + ".tmp")
    shutil.copy2(checkpoint, tmp)
    tmp.replace(target)
    sha = _digest(target)
    last_metrics = {
        "dataset_type": metrics.get("dataset_type", "real-tissue"),
        "metrics": {k: v for k, v in metrics.items() if k != "dataset_type"},
        "updated_at_utc": datetime.utcnow().isoformat() + "Z",
    }
    (dest / "last_metrics.json").write_text(json.dumps(last_metrics, indent=2), encoding="utf-8")
    history_dir = dest / "history"
    history_dir.mkdir(exist_ok=True)
    stamp = datetime.utcnow().strftime("%Y-%m-%dT%H%M%S")
    history = {
        "saved_at_utc": datetime.utcnow().isoformat() + "Z",
        "train_label": Path(train_dir).name if train_dir else None,
        "parent_model_id": parent_model_id,
        "hyperparameters": config or {},
        "dataset_type": last_metrics["dataset_type"],
        "metrics": last_metrics,
        "replaced_in_place": replaced,
    }
    (history_dir / f"{stamp}_{history['train_label'] or name}.json").write_text(
        json.dumps(history, indent=2), encoding="utf-8"
    )
    manifest = {
        "model_id": name,
        "stage": STAGE,
        "family": FAMILY,
        "parent_checkpoint": parent_model_id,
        "weights_file": WEIGHTS_NAME,
        "weights_sha256": sha,
        "training_run_dir": train_dir,
        "created_at_utc": datetime.utcnow().isoformat() + "Z",
        "replaced_in_place": replaced,
        "validation": last_metrics,
    }
    (dest / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    (dest / "config.yaml").write_text(json.dumps(config or {}, indent=2), encoding="utf-8")
    for row in db.scalars(select(ModelRegistry).where(ModelRegistry.name == name)):
        if is_part2(row) and not _metrics(row).get("seed"):
            meta = _metrics(row)
            meta["deleted"] = True
            row.metrics_json = json.dumps(meta)
    ident = str(uuid.uuid4())
    model = ModelRegistry(
        id=ident,
        project_id=None,
        name=name,
        architecture=FAMILY,
        checkpoint_format=FAMILY,
        checkpoint_path=str(target),
        parent_model_id=parent_model_id,
        metrics_json=json.dumps(
            dict(sha256=sha, seed=False, stage=STAGE, family=FAMILY, finetunable=True, last_metrics=last_metrics)
        ),
    )
    db.add(model)
    db.commit()
    db.refresh(model)
    return model


def delete_model(db: Session, model_id: str) -> dict[str, Any]:
    model = get_model(db, model_id)
    if is_seed(model):
        meta = _metrics(model)
        meta["deleted"] = True
        model.metrics_json = json.dumps(meta)
        db.commit()
        return dict(id=model_id, deleted=True, seed=True)
    folder = Path(model.checkpoint_path).parent
    if folder.is_dir() and folder.parent == models_part2_root():
        shutil.rmtree(folder, ignore_errors=True)
    meta = _metrics(model)
    meta["deleted"] = True
    model.metrics_json = json.dumps(meta)
    db.commit()
    return dict(id=model_id, deleted=True, seed=False)
