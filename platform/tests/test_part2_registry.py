"""Part-2 Cellpose-SAM registry, stub train/run, Save and Discard."""

from __future__ import annotations

import os
import time

import numpy as np


def _wait(client, headers, path, timeout=30):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = client.get(path, headers=headers)
        assert last.status_code == 200, last.text
        status = last.json().get("status")
        if status in {"completed", "failed", "canceled"}:
            return last.json()
        time.sleep(0.2)
    raise AssertionError(f"Timed out waiting for {path}: {last.text if last else 'none'}")


def _cell(client, auth_header, fixture_dir):
    project = client.post(
        "/api/projects",
        headers=auth_header,
        json={"name": "part2", "source_folder": str(fixture_dir)},
    ).json()
    project_id = project["id"]
    stack = client.post(
        f"/api/projects/{project_id}/stacks",
        headers=auth_header,
        json={"name": "S", "planes": [{"order_index": 0, "filename": "plane_a.tif", "z_um": 0}]},
    ).json()
    detail = client.get(f"/api/stacks/{stack['id']}", headers=auth_header).json()
    plane_id = detail["planes"][0]["id"]
    tiles = client.get(
        f"/api/stacks/{stack['id']}/planes/{plane_id}/detection-tiles",
        headers=auth_header,
    ).json()["tiles"]
    tile_id = tiles[0]["id"]
    client.put(
        f"/api/detection-tiles/{tile_id}/boxes",
        headers=auth_header,
        json={"base_version": 1, "boxes": [{"xyxy": [40, 50, 120, 140]}]},
    )
    client.post(f"/api/detection-tiles/{tile_id}/complete", headers=auth_header)
    cell_id = client.get(f"/api/projects/{project_id}/cell-sets", headers=auth_header).json()[0]["id"]
    client.post(
        f"/api/cell-sets/{cell_id}/mask",
        headers=auth_header,
        json={
            "plane_key": "000",
            "mode": "draw",
            "points": [[20, 20], [90, 20], [90, 90], [20, 90]],
            "closed": True,
        },
    )
    client.post(f"/api/cell-sets/{cell_id}/complete", headers=auth_header)
    return project_id, cell_id


def test_part2_runtime_prefers_installed_dev_env(client, tmp_path, monkeypatch):
    from annotator_platform import config as cfgmod
    from annotator_platform.services.part2.paths import seed_runtime_root

    settings = cfgmod.get_settings()
    settings.storage.six_folder_layout = True
    settings.storage.root = str(tmp_path / "development" / "staging")
    (tmp_path / "development" / "staging").mkdir(parents=True)
    configured = tmp_path / "main" / "venv" / "detectors"
    configured.mkdir(parents=True)
    settings.astroseg.detector_runtime_root = configured
    runtime = tmp_path / "development" / "runtimes" / "part2-cellpose" / "env" / "bin"
    runtime.mkdir(parents=True)
    (runtime / "python").write_text("#!/bin/sh\n", encoding="utf-8")
    found = seed_runtime_root()
    assert found == tmp_path / "development" / "runtimes" / "part2-cellpose"


def test_part2_seed_listed(client, auth_header):
    body = client.get("/api/models?stage=part2", headers=auth_header).json()
    assert body["stage"] == "part2"
    assert any(row["name"] == "cpsam" for row in body["models"])


def test_part2_seed_ignores_placeholder_when_cache_exists(client, auth_header, tmp_path, monkeypatch):
    cache = tmp_path / "cellpose-models"
    cache.mkdir()
    weights = cache / "cpsam_v2"
    weights.write_bytes(b"w" * 1_000_000)
    monkeypatch.setenv("CELLPOSE_LOCAL_MODELS_PATH", str(cache))
    from annotator_platform.db.session import SessionLocal
    from annotator_platform.services.part2 import registry

    db = SessionLocal()
    try:
        listed = registry.list_models(db)
        seed = next(row for row in listed["models"] if row["name"] == "cpsam")
        assert seed["checkpoint_path"] == str(weights)
        cfg = registry.model_runtime_config(db, seed["id"])
        assert cfg["checkpoint"] == str(weights)
    finally:
        db.close()


def test_part2_seed_prefers_installed_project_weights(client, auth_header, tmp_path, monkeypatch):
    cache = tmp_path / "cellpose-models"
    cache.mkdir()
    cached = cache / "cpsam_v2"
    cached.write_bytes(b"c" * 1_000_000)
    monkeypatch.setenv("CELLPOSE_LOCAL_MODELS_PATH", str(cache))
    from annotator_platform.db.session import SessionLocal
    from annotator_platform.services.part1.paths import models_part2_root
    from annotator_platform.services.part2 import registry

    seed_path = models_part2_root() / "cpsam" / "cpsam"
    seed_path.parent.mkdir(parents=True, exist_ok=True)
    seed_path.write_bytes(b"s" * 1_000_000)
    db = SessionLocal()
    try:
        listed = registry.list_models(db)
        seed = next(row for row in listed["models"] if row["name"] == "cpsam")
        assert seed["checkpoint_path"] == str(seed_path)
        cfg = registry.model_runtime_config(db, seed["id"])
        assert cfg["checkpoint"] == str(seed_path)
    finally:
        db.close()


def test_part2_run_proposal_accept(client, auth_header, fixture_dir, monkeypatch):
    monkeypatch.setenv("PIXCELL_PART2_STUB", "1")
    os.environ["PIXCELL_PART2_STUB"] = "1"
    project_id, cell_id = _cell(client, auth_header, fixture_dir)
    models = client.get("/api/models?stage=part2", headers=auth_header).json()["models"]
    model_id = models[0]["id"]
    client.post(f"/api/cell-sets/{cell_id}/reopen", headers=auth_header)
    started = client.post(
        f"/api/projects/{project_id}/part2/runs",
        headers=auth_header,
        json={"model_id": model_id, "scope": "cell", "cell_id": cell_id},
    )
    assert started.status_code == 200, started.text
    status = _wait(client, auth_header, f"/api/part2/runs/{started.json()['id']}")
    assert status["status"] == "completed", status
    proposal = client.get(
        f"/api/cell-sets/{cell_id}/part2/runs/{started.json()['id']}/proposal/000",
        headers=auth_header,
    )
    assert proposal.status_code == 200, proposal.text
    assert proposal.content.startswith(b"\x93NUMPY")
    accepted = client.post(
        f"/api/cell-sets/{cell_id}/part2/runs/{started.json()['id']}/accept",
        headers=auth_header,
        json={"plane_key": "000"},
    )
    assert accepted.status_code == 200, accepted.text
    mask = client.get(f"/api/cell-sets/{cell_id}/mask/000", headers=auth_header)
    assert mask.status_code == 200
    arr = np.load(__import__("io").BytesIO(mask.content), allow_pickle=False)
    assert arr.any()


def test_part2_train_save_and_discard(client, auth_header, fixture_dir, monkeypatch):
    monkeypatch.setenv("PIXCELL_PART2_STUB", "1")
    os.environ["PIXCELL_PART2_STUB"] = "1"
    project_id, cell_id = _cell(client, auth_header, fixture_dir)
    models = client.get("/api/models?stage=part2", headers=auth_header).json()["models"]
    started = client.post(
        f"/api/projects/{project_id}/part2/train",
        headers=auth_header,
        json={"model_id": models[0]["id"], "cell_ids": [cell_id], "name_hint": "cpsam-ft"},
    )
    assert started.status_code == 200, started.text
    train_id = started.json()["id"]
    status = _wait(client, auth_header, f"/api/part2/train/{train_id}")
    assert status["status"] == "completed", status
    assert status["summary"]["metrics"]["dataset_type"] == "real-tissue"
    discarded = client.post(f"/api/part2/train/{train_id}/discard", headers=auth_header)
    assert discarded.status_code == 200, discarded.text

    started = client.post(
        f"/api/projects/{project_id}/part2/train",
        headers=auth_header,
        json={"model_id": models[0]["id"], "cell_ids": [cell_id], "name_hint": "cpsam-save"},
    )
    train_id = started.json()["id"]
    status = _wait(client, auth_header, f"/api/part2/train/{train_id}")
    assert status["status"] == "completed", status
    saved = client.post(
        f"/api/part2/train/{train_id}/save",
        headers=auth_header,
        json={"name": "cpsam-demo"},
    )
    assert saved.status_code == 200, saved.text
    listed = client.get("/api/models?stage=part2", headers=auth_header).json()["models"]
    assert any(row["name"] == "cpsam-demo" for row in listed)
