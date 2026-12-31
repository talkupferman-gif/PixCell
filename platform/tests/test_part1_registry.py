"""Part-1 registry paths, overwrite publish, and hyperparameter defaults."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from annotator_platform.config import Settings, set_settings_override
from annotator_platform.services.part1.hyperparams import defaults_for_family, merge_hyperparameters
from annotator_platform.services.part1.paths import model_dir, models_part1_root, validate_model_name


@pytest.fixture()
def part1_settings(tmp_path: Path):
    settings = Settings(
        storage={"root": str(tmp_path / "storage"), "six_folder_layout": False},
        database={"url": f"sqlite:///{tmp_path / 'part1.db'}"},
        auth={"bootstrap_admin_password": "test-pass"},
        app={"secret_key": "test-secret-key-32bytes-minimum!!"},
        astroseg={"detector_model_root": str(tmp_path / "models_root")},
    )
    set_settings_override(settings)
    (tmp_path / "models_root").mkdir(parents=True)
    yield settings
    set_settings_override(None)


def test_validate_model_name():
    assert validate_model_name("astro-v1") == "astro-v1"
    with pytest.raises(ValueError):
        validate_model_name("../evil")
    with pytest.raises(ValueError):
        validate_model_name("part1")


def test_models_part1_root(part1_settings, tmp_path: Path):
    root = models_part1_root()
    assert root == Path(part1_settings.astroseg.detector_model_root) / "part1"


def test_hyperparam_defaults():
    from annotator_platform.services.part1.hyperparams import schema_for_family

    d = defaults_for_family("yolo11")
    assert d["epochs"] == 3
    assert d["seed"] == 27
    assert d["augment"] is True
    merged = merge_hyperparameters("yolo11", {"epochs": 10, "unknown": 1})
    assert merged["epochs"] == 10
    assert "unknown" not in merged
    schema = schema_for_family("yolo11")
    assert all(f.get("help") for f in schema)


def test_publish_overwrite(part1_settings, tmp_path: Path, monkeypatch):
    monkeypatch.setenv("ANNOTATOR_ALLOW_INSECURE_DEFAULTS", "1")
    from annotator_platform.db import session as db_session
    from annotator_platform.services.part1 import registry

    db_session.init_db(reset=True)
    weights = tmp_path / "child.pt"
    weights.write_bytes(b"weights-v1")
    assert db_session.SessionLocal is not None
    with db_session.SessionLocal() as db:
        row = registry.publish_overwrite(
            db,
            name="demo-model",
            family="yolo11",
            checkpoint=weights,
            parent_model_id=None,
            metrics={"mAP50": 0.1, "dataset_type": "synthetic"},
            train_dir="train/part1/2026-01-01_1200_demo",
        )
        assert row.name == "demo-model"
        dest = model_dir("demo-model")
        assert (dest / "manifest.json").is_file()
        assert (dest / "last_metrics.json").is_file()
        manifest = json.loads((dest / "manifest.json").read_text())
        assert manifest["replaced_in_place"] is False
        history_files = sorted((dest / "history").glob("*.json"))
        assert len(history_files) == 1
        first = json.loads(history_files[0].read_text())
        assert first["metrics"]["metrics"]["mAP50"] == 0.1
        listed = registry.list_model_history(db, row.id)
        assert len(listed["history"]) == 1

    weights.write_bytes(b"weights-v2-longer")
    with db_session.SessionLocal() as db:
        row2 = registry.publish_overwrite(
            db,
            name="demo-model",
            family="yolo11",
            checkpoint=weights,
            parent_model_id=None,
            metrics={"mAP50": 0.2, "dataset_type": "synthetic"},
            train_dir="train/part1/2026-01-02_1200_demo",
            config={"seed": 27, "epochs": 3},
        )
        assert row2.name == "demo-model"
        manifest = json.loads((model_dir("demo-model") / "manifest.json").read_text())
        assert manifest["replaced_in_place"] is True
        assert (model_dir("demo-model") / "yolo11.pt").read_bytes() == b"weights-v2-longer"
        last = json.loads((model_dir("demo-model") / "last_metrics.json").read_text())
        assert last["metrics"]["mAP50"] == 0.2
        history_files = sorted((model_dir("demo-model") / "history").glob("*.json"))
        assert len(history_files) == 2
        scores = [json.loads(path.read_text())["metrics"]["metrics"]["mAP50"] for path in history_files]
        assert scores == [0.1, 0.2]
        listed = registry.list_model_history(db, row2.id)
        assert len(listed["history"]) == 2
        assert listed["latest"]["metrics"]["mAP50"] == 0.2


def test_models_api_part2_seed(client, auth_header):
    res = client.get("/api/models?stage=part2", headers=auth_header)
    assert res.status_code == 200
    body = res.json()
    assert body["stage"] == "part2"
    assert any(row.get("name") == "cpsam" and row.get("seed") for row in body["models"])


def test_models_api_part1(client, auth_header):
    res = client.get("/api/models?stage=part1", headers=auth_header)
    assert res.status_code == 200
    body = res.json()
    assert body["stage"] == "part1"
    assert "families" in body
    assert len(body["families"]) == 4


def test_model_history_api_missing(client, auth_header):
    res = client.get("/api/models/part1/missing-model/history", headers=auth_header)
    assert res.status_code == 404


def test_list_models_dedupes_seeds_and_hides_cellfinder(part1_settings, tmp_path: Path, monkeypatch):
    monkeypatch.setenv("ANNOTATOR_ALLOW_INSECURE_DEFAULTS", "1")
    from annotator_platform.db import session as db_session
    from annotator_platform.db.models import ModelRegistry
    from annotator_platform.services.part1 import registry

    db_session.init_db(reset=True)
    assert db_session.SessionLocal is not None
    with db_session.SessionLocal() as db:
        db.add(
            ModelRegistry(
                id="seed-global-yolo11",
                project_id=None,
                name="YOLO11m · COCO seed (fine-tunable)",
                architecture="yolo11",
                checkpoint_format="yolo11",
                checkpoint_path=str(tmp_path / "yolo11m.pt"),
                metrics_json=json.dumps({"seed": True, "stage": "part1"}),
            )
        )
        db.add(
            ModelRegistry(
                id="seed-project-yolo11",
                project_id="proj-1",
                name="YOLO11m · COCO seed (fine-tunable)",
                architecture="yolo11",
                checkpoint_format="yolo11",
                checkpoint_path=str(tmp_path / "yolo11m.pt"),
                metrics_json=json.dumps({"seed": True, "stage": "part1"}),
            )
        )
        db.add(
            ModelRegistry(
                id="cellfinder-legacy",
                project_id=None,
                name="cellfinder-nuclei",
                architecture="cellfinder",
                checkpoint_format="cellfinder",
                checkpoint_path=str(tmp_path / "cf.pt"),
                metrics_json=json.dumps({"seed": True, "stage": "part1"}),
            )
        )
        db.add(
            ModelRegistry(
                id="pub-project",
                project_id="proj-1",
                name="lab-astro-v1",
                architecture="yolo11",
                checkpoint_format="yolo11",
                checkpoint_path=str(tmp_path / "child.pt"),
                metrics_json=json.dumps({"seed": False, "stage": "part1"}),
            )
        )
        db.commit()
        listed = registry.list_models(db)["models"]
        names = [m["name"] for m in listed]
        ids = [m["id"] for m in listed]
        assert ids.count("seed-global-yolo11") + ids.count("seed-project-yolo11") == 1
        assert "seed-global-yolo11" in ids
        assert "lab-astro-v1" in names
        assert not any("cellfinder" in (m["name"] or "").lower() for m in listed)
        assert not any((m["architecture"] or "").startswith("cellfinder") for m in listed)


def test_delete_seed_model_soft_hides(part1_settings, tmp_path: Path, monkeypatch):
    monkeypatch.setenv("ANNOTATOR_ALLOW_INSECURE_DEFAULTS", "1")
    from annotator_platform.db import session as db_session
    from annotator_platform.db.models import ModelRegistry
    from annotator_platform.services.part1 import registry

    db_session.init_db(reset=True)
    assert db_session.SessionLocal is not None
    with db_session.SessionLocal() as db:
        db.add(
            ModelRegistry(
                id="seed-to-delete",
                project_id=None,
                name="YOLO11m · COCO seed (fine-tunable)",
                architecture="yolo11",
                checkpoint_format="yolo11",
                checkpoint_path=str(tmp_path / "yolo11m.pt"),
                metrics_json=json.dumps({"seed": True, "stage": "part1"}),
            )
        )
        db.commit()
        out = registry.delete_model(db, "seed-to-delete", remove_boxes=True)
        assert out.get("seed") is True
        assert out.get("weights_deleted") is False
        listed = registry.list_models(db)["models"]
        assert all(m["id"] != "seed-to-delete" for m in listed)
