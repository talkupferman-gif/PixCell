"""Stage-1 detector families: catalog contract, API routing, worker dispatch.

No GPU or real weights are needed. Seed checkpoints are tiny placeholder files,
Slurm submission is captured, and the worker runs against a fake detector.
"""

from __future__ import annotations

import hashlib
import json
import sys
import typing
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from annotator_platform.services import detector_catalog as catalog

NEW_FAMILIES = ["yolo11", "rtdetr", "rfdetr-small"]
WHOLE_CELL_FAMILIES = ["bbbc-yolov5", *NEW_FAMILIES]
WORKERS = Path(__file__).resolve().parents[1] / "backend" / "annotator_platform" / "workers"


# --- catalog contract -------------------------------------------------------------


def test_catalog_contract_is_consistent():
    assert catalog.ALL_FAMILIES == (catalog.FAMILY, *catalog.PRETRAINED)
    assert set(WHOLE_CELL_FAMILIES) == catalog.WHOLE_CELL
    assert catalog.DETECTOR_ARCHITECTURES == catalog.WHOLE_CELL | {catalog.FAMILY}
    assert set(catalog.LABELS) == set(catalog.ALL_FAMILIES)
    assert catalog.COCO_SEEDS == set(NEW_FAMILIES)
    assert set(catalog.CHECKPOINT_NAMES) == catalog.WHOLE_CELL


def test_each_family_writes_a_distinct_checkpoint_name():
    names = [catalog.checkpoint_name(f) for f in catalog.ALL_FAMILIES]
    assert len(set(names)) == len(names)
    assert catalog.checkpoint_name("rfdetr-small").endswith(".pth")
    assert catalog.checkpoint_name("bbbc-yolov5") == "yolov5.pt"
    assert catalog.checkpoint_name(catalog.FAMILY) == catalog.DEFAULT_CHECKPOINT_NAME


def test_api_accepts_exactly_the_catalog_families():
    from annotator_platform.api import detectors

    assert typing.get_args(detectors.DetectorFamily) == catalog.ALL_FAMILIES
    for family in catalog.ALL_FAMILIES:
        assert detectors.Run(model_id="m", family=family).family == family
    with pytest.raises(ValueError):
        detectors.Run(model_id="m", family="yolov9")


def test_unknown_family_is_not_silently_given_a_runtime(client, detector_root):
    from fastapi import HTTPException
    from annotator_platform.api import detectors

    with pytest.raises(HTTPException) as err:
        detectors.bind_runtime({"family": "yolov9"})
    assert err.value.status_code == 422
    assert detectors.bind_runtime({})["family"] == catalog.FAMILY


# --- fixtures ---------------------------------------------------------------------


@pytest.fixture()
def detector_root(client, tmp_path):
    """A cluster-style detector folder holding all four seed checkpoints."""
    from annotator_platform import config as cfgmod

    root = tmp_path / "detectors"
    runtime = root / "whole-cell-v1"
    runtime.mkdir(parents=True)
    lines = []
    for family, (_, filename) in catalog.PRETRAINED.items():
        data = f"seed-{family}".encode()
        (runtime / filename).write_bytes(data)
        lines.append(f"{hashlib.sha256(data).hexdigest()}  {filename}")
    (runtime / "weights.sha256").write_text("\n".join(lines) + "\n")
    (root / "cellfinder.pt").write_bytes(b"cellfinder")
    base = cfgmod.get_settings()
    cfgmod.set_settings_override(
        base.model_copy(update={"astroseg": cfgmod.AstroSegCfg(detector_model_root=root)})
    )
    return root


@pytest.fixture()
def project(client, auth_header, fixture_dir):
    made = client.post(
        "/api/projects",
        headers=auth_header,
        json={"name": "Detectors", "source_folder": str(fixture_dir)},
    ).json()
    stack = client.post(
        f"/api/projects/{made['id']}/stacks",
        headers=auth_header,
        json={"name": "S", "planes": [{"order_index": 0, "filename": "plane_a.tif", "z_um": 0}]},
    ).json()
    plane = client.get(f"/api/stacks/{stack['id']}", headers=auth_header).json()["planes"][0]
    grid = client.get(
        f"/api/stacks/{stack['id']}/planes/{plane['id']}/detection-tiles", headers=auth_header
    )
    assert grid.status_code == 200, grid.text
    return SimpleNamespace(id=made["id"], tile=grid.json()["tiles"][0]["id"])


@pytest.fixture()
def submitted(monkeypatch):
    """Capture Slurm submissions instead of running the worker."""
    calls = []

    def fake(db, **kwargs):
        calls.append(kwargs)
        return SimpleNamespace(id="job-" + str(len(calls)), status="queued", error_message=None)

    monkeypatch.setattr("annotator_platform.api.detectors.create_and_submit_job", fake)
    return calls


def registry(client, auth_header, project):
    response = client.get(f"/api/projects/{project.id}/box-detectors", headers=auth_header)
    assert response.status_code == 200, response.text
    return response.json()


def seed_model(client, auth_header, project, family):
    models = [m for m in registry(client, auth_header, project)["models"] if m["architecture"] == family]
    assert len(models) == 1
    return models[0]["id"]


# --- registry / UI surface ---------------------------------------------------------


def test_registry_lists_every_whole_cell_family(client, auth_header, detector_root, project):
    data = registry(client, auth_header, project)
    assert {m["architecture"] for m in data["models"]} == catalog.WHOLE_CELL
    assert {m["label"] for m in data["models"]} == {catalog.LABELS[f] for f in catalog.WHOLE_CELL}
    families = {f["id"]: f for f in data["families"]}
    assert list(families) == list(catalog.ALL_FAMILIES)
    for family in WHOLE_CELL_FAMILIES:
        assert families[family]["seed_installed"] is True
        assert families[family]["coco_seed"] == (family in NEW_FAMILIES)
    assert families[catalog.FAMILY]["seed_installed"] is None
    assert "cellfinder.pt" in data["files"]


def test_registry_reports_missing_seeds_without_a_detector_root(client, auth_header, project):
    data = registry(client, auth_header, project)
    assert data["models"] == []
    assert [f["id"] for f in data["families"]] == list(catalog.ALL_FAMILIES)
    assert all(f["seed_installed"] is False for f in data["families"] if f["id"] in catalog.WHOLE_CELL)


def test_registry_hides_a_seed_whose_checksum_is_unlisted(client, auth_header, detector_root, project):
    manifest = detector_root / "whole-cell-v1" / "weights.sha256"
    manifest.write_text(
        "".join(l + "\n" for l in manifest.read_text().splitlines() if "rtdetr" not in l)
    )
    data = registry(client, auth_header, project)
    assert "rtdetr" not in {m["architecture"] for m in data["models"]}
    assert {f["id"]: f["seed_installed"] for f in data["families"]}["rtdetr"] is False


# --- inference routing -------------------------------------------------------------


@pytest.mark.parametrize("family", WHOLE_CELL_FAMILIES)
def test_run_routes_each_family_to_the_whole_cell_runtime(
    client, auth_header, detector_root, project, submitted, family
):
    model = seed_model(client, auth_header, project, family)
    response = client.post(
        f"/api/detection-tiles/{project.tile}/detector-runs",
        headers=auth_header,
        json={"model_id": model, "family": family},
    )
    assert response.status_code == 200, response.text
    (call,) = submitted
    config = call["config"]
    assert call["kind"] == "predict"
    assert config["action"] == "cellfinder_detect"
    assert config["family"] == family
    assert Path(config["runtime"]) == (detector_root / "whole-cell-v1").resolve()
    seed_file = catalog.PRETRAINED[family][1]
    assert Path(config["checkpoint"]).name == seed_file
    assert config["sha256"] == hashlib.sha256(f"seed-{family}".encode()).hexdigest()
    assert config["tiles"][0][0] == project.tile


def test_run_without_family_uses_the_checkpoints_own_family(
    client, auth_header, detector_root, project, submitted
):
    """Older clients never sent a family; YOLOv5 runs must keep working."""
    model = seed_model(client, auth_header, project, "bbbc-yolov5")
    response = client.post(
        f"/api/detection-tiles/{project.tile}/detector-runs",
        headers=auth_header,
        json={"model_id": model},
    )
    assert response.status_code == 200, response.text
    assert submitted[0]["config"]["family"] == "bbbc-yolov5"


def test_run_rejects_a_family_that_does_not_match_the_checkpoint(
    client, auth_header, detector_root, project, submitted
):
    model = seed_model(client, auth_header, project, "yolo11")
    response = client.post(
        f"/api/detection-tiles/{project.tile}/detector-runs",
        headers=auth_header,
        json={"model_id": model, "family": "rtdetr"},
    )
    assert response.status_code == 422
    assert not submitted


def test_run_rejects_an_unknown_family(client, auth_header, detector_root, project, submitted):
    model = seed_model(client, auth_header, project, "yolo11")
    response = client.post(
        f"/api/detection-tiles/{project.tile}/detector-runs",
        headers=auth_header,
        json={"model_id": model, "family": "yolov9"},
    )
    assert response.status_code == 422
    assert not submitted


def test_registering_a_checkpoint_uses_the_cellfinder_runtime(
    client, auth_header, detector_root, project, submitted
):
    response = client.post(
        f"/api/projects/{project.id}/box-detectors",
        headers=auth_header,
        json={"checkpoint": "cellfinder.pt", "name": "CF"},
    )
    assert response.status_code == 200, response.text
    config = submitted[0]["config"]
    assert config["family"] == catalog.FAMILY
    assert Path(config["runtime"]) == (detector_root / "runtime-v12").resolve()


# --- fine-tune routing -------------------------------------------------------------


def freeze(project_id, storage_root):
    snapshot = [
        dict(tile_id="t", version=1, rect=[0, 0, 512, 512], donor="d", split="train", slide="s", boxes=[[10, 10, 90, 90]])
    ]
    payload = json.dumps(snapshot, sort_keys=True).encode()
    ident = hashlib.sha256(payload).hexdigest()
    folder = storage_root / "simple_datasets" / project_id / "reviewed_tiles"
    folder.mkdir(parents=True)
    (folder / (ident + ".json")).write_bytes(payload)
    return ident, snapshot


@pytest.mark.parametrize("family", WHOLE_CELL_FAMILIES)
def test_train_routes_each_family_and_keeps_lineage(
    client, auth_header, detector_root, project, submitted, family
):
    from annotator_platform.config import get_settings

    dataset, snapshot = freeze(project.id, get_settings().storage_root)
    model = seed_model(client, auth_header, project, family)
    response = client.post(
        f"/api/projects/{project.id}/box-detectors/train",
        headers=auth_header,
        json={"model_id": model, "family": family, "dataset_id": dataset, "name": "child", "epochs": 2},
    )
    assert response.status_code == 200, response.text
    (call,) = submitted
    config = call["config"]
    assert call["kind"] == "train"
    assert config["action"] == "cellfinder_train"
    assert config["family"] == family
    assert config["model_id"] == model
    assert config["dataset_id"] == dataset
    assert config["snapshot"] == snapshot
    assert config["epochs"] == 2
    assert Path(config["runtime"]) == (detector_root / "whole-cell-v1").resolve()


def test_train_rejects_a_family_that_does_not_match_the_parent(
    client, auth_header, detector_root, project, submitted
):
    from annotator_platform.config import get_settings

    dataset, _ = freeze(project.id, get_settings().storage_root)
    model = seed_model(client, auth_header, project, "rtdetr")
    response = client.post(
        f"/api/projects/{project.id}/box-detectors/train",
        headers=auth_header,
        json={"model_id": model, "family": "yolo11", "dataset_id": dataset, "name": "child"},
    )
    assert response.status_code == 422
    assert not submitted


@pytest.mark.parametrize("family", catalog.ALL_FAMILIES)
def test_trained_detector_registers_with_its_family(client, auth_header, project, family):
    from annotator_platform.db.session import SessionLocal
    from annotator_platform.services.jobs import register_model

    with SessionLocal() as db:
        detector = register_model(
            db, name="child", checkpoint_path="/x", project_id=project.id, architecture=family
        )
        volume = register_model(
            db, name="volume", checkpoint_path="/y", project_id=project.id, architecture="2.5d"
        )
        assert detector.checkpoint_format == family
        assert volume.checkpoint_format == "astroseg-volume-v1"


# --- worker dispatch ---------------------------------------------------------------


class FakeDetector:
    def __init__(self):
        self.steps = 0
        self.saved = None

    def predict(self, image, floor=0.05):
        return []

    def optimizer(self, lr):
        return object()

    def train_step(self, image, boxes, optimizer, clipped=()):
        self.steps += 1
        return 0.25

    def save(self, path):
        Path(path).write_bytes(b"weights")
        self.saved = Path(path)


class FakeSlide:
    def __init__(self, path):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read_region(self, xy, level, size):
        return Image.new("RGBA", size, (200, 180, 160, 255))


@pytest.fixture()
def worker(monkeypatch, tmp_path):
    """detector_job with its slide and model loader faked; whole-cell re-exec disabled."""
    monkeypatch.syspath_prepend(str(WORKERS))
    from annotator_platform.workers import detector_job

    detector = FakeDetector()
    runtime = tmp_path / "runtime"
    monkeypatch.setattr(sys, "prefix", str(runtime / "env"))
    monkeypatch.setattr(detector_job.openslide, "OpenSlide", FakeSlide)
    monkeypatch.setattr(
        detector_job, "load_family", lambda family, runtime_, checkpoint: (detector, "rev", "prep")
    )
    job = tmp_path / "job"
    job.mkdir()
    checkpoint = tmp_path / "parent.pt"
    checkpoint.write_bytes(b"parent")
    return SimpleNamespace(module=detector_job, detector=detector, job=job, runtime=runtime, checkpoint=checkpoint)


def write_config(w, **extra):
    config = dict(checkpoint=str(w.checkpoint), runtime=str(w.runtime), **extra)
    (w.job / "config.json").write_text(json.dumps(config))


@pytest.mark.parametrize("family", catalog.ALL_FAMILIES)
def test_worker_registers_a_checkpoint_under_its_family(worker, family):
    write_config(worker, family=family, action="register", name="seed")
    worker.module.run(worker.job)
    result = json.loads((worker.job / "result.json").read_text())
    assert result["kind"] == "train"
    assert result["architecture"] == family
    assert (worker.job / "done").is_file()


@pytest.mark.parametrize("family", WHOLE_CELL_FAMILIES)
def test_worker_fine_tunes_each_family_and_names_the_child(worker, family):
    snapshot = [
        dict(tile_id="t", version=1, rect=[0, 0, 512, 512], donor="d", split="train", slide="s", boxes=[[100, 100, 200, 200]])
    ]
    write_config(
        worker, family=family, action="cellfinder_train", name="child", model_id="parent",
        dataset_id="abc", snapshot=snapshot, epochs=2, lr=1e-5,
    )
    worker.module.run(worker.job)
    result = json.loads((worker.job / "result.json").read_text())
    assert worker.detector.steps == 2
    assert result["kind"] == "train"
    assert result["architecture"] == family
    assert result["parent_model_id"] == "parent"
    assert Path(result["checkpoint"]).name == catalog.checkpoint_name(family)
    assert result["metrics"]["sha256"] == hashlib.sha256(b"weights").hexdigest()
    assert result["metrics"]["dataset_id"] == "abc"


def test_worker_refuses_to_fine_tune_on_cpu_when_cuda_is_required(worker, monkeypatch):
    torch = pytest.importorskip("torch")
    monkeypatch.setattr(torch.cuda, "is_available", lambda: False)
    write_config(
        worker, family="yolo11", action="cellfinder_train", name="child", model_id="p",
        snapshot=[], epochs=1, lr=1e-5, require_cuda=True,
    )
    with pytest.raises(RuntimeError, match="CUDA is required"):
        worker.module.run(worker.job)
    assert worker.detector.steps == 0


def test_worker_rejects_an_unknown_action(worker):
    write_config(worker, family="yolo11", action="bogus")
    with pytest.raises(ValueError, match="Unknown box detector action"):
        worker.module.run(worker.job)
    assert not (worker.job / "done").exists()
