"""LIF project intake: convert a read-only LIF into per-project stacks and open them."""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

TOOLS = Path(__file__).resolve().parents[2] / "tools" / "lif_conversion"
ASTROSEG_SRC = Path(__file__).resolve().parents[2] / "astroseg" / "src"
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(TOOLS / "tests"))
sys.path.insert(0, str(ASTROSEG_SRC))

pytest.importorskip("readlif")
from synthetic_lif import planes_pattern, write_synthetic_lif  # noqa: E402

LUTS = ["Blue", "Yellow", "Green", "Red"]


@pytest.fixture()
def lif_env(tmp_path, monkeypatch):
    svs = tmp_path / "svs_folder"
    svs.mkdir()
    raw = tmp_path / "raw_lif"
    raw.mkdir()
    lif = write_synthetic_lif(
        raw / "demo.lif",
        [dict(name="field_a", luts=LUTS, px_um=0.5, z_step_um=1.0, data=planes_pattern(4, 4, 32, 40))],
    )
    from annotator_platform import config as cfgmod

    monkeypatch.setenv("ANNOTATOR_TEST", "1")
    settings = cfgmod.Settings(
        source=cfgmod.SourceCfg(
            permitted_roots=[str(svs)],
            import_roots=[str(raw)],
        ),
        storage=cfgmod.StorageCfg(root=str(tmp_path / "storage")),
        database=cfgmod.DatabaseCfg(url=f"sqlite:///{tmp_path / 'test.db'}"),
        auth=cfgmod.AuthCfg(bootstrap_admin_password="test-pass"),
        app=cfgmod.AppCfg(secret_key="test-secret-key-32bytes-minimum!!"),
        astroseg=cfgmod.AstroSegCfg(package_path=str(ASTROSEG_SRC.parent)),
    )
    cfgmod.set_settings_override(settings)
    from annotator_platform.db.session import init_db
    from annotator_platform.app import create_app

    init_db(reset=True)
    app = create_app()
    with TestClient(app) as client:
        login = client.post("/api/auth/login", json={"username": "admin", "password": "test-pass"})
        assert login.status_code == 200, login.text
        headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
        yield {
            "client": client,
            "headers": headers,
            "svs": svs,
            "raw": raw,
            "lif": lif,
            "storage": tmp_path / "storage",
            "before": (lif.stat().st_size, lif.stat().st_mtime_ns),
        }
    cfgmod.set_settings_override(None)


def test_lif_project_converts_registers_and_serves_tiles(lif_env):
    client = lif_env["client"]
    headers = lif_env["headers"]
    lif = lif_env["lif"]

    browse_raw = client.post("/api/files/browse", headers=headers, json={"path": str(lif_env["raw"])})
    assert browse_raw.status_code == 403

    create_from_raw = client.post(
        "/api/projects",
        headers=headers,
        json={"name": "Raw LIF folder", "source_folder": str(lif_env["raw"])},
    )
    assert create_from_raw.status_code == 403

    roots = client.get("/api/lif/import-roots", headers=headers)
    assert roots.status_code == 200
    assert roots.json()["roots"] == [str(lif_env["raw"].resolve())]

    listing = client.post("/api/lif/browse", headers=headers, json={"path": str(lif_env["raw"])})
    assert listing.status_code == 200
    names = {entry["name"] for entry in listing.json()["entries"]}
    assert "demo.lif" in names

    created = client.post(
        "/api/projects/lif",
        headers=headers,
        json={"name": "LIF demo", "lif_path": str(lif), "detector_tile_size": 1024, "detector_overlap": 128},
    )
    assert created.status_code == 200, created.text
    body = created.json()
    project_id = body["id"]
    converted = Path(body["source_folder"])
    assert converted.is_dir()
    assert converted == (lif_env["storage"] / "cell_sets" / project_id / "converted").resolve()
    assert body["stack_count"] == 2
    assert (lif.stat().st_size, lif.stat().st_mtime_ns) == lif_env["before"]
    assert not any(lif_env["raw"].rglob("*.tif"))
    assert not any(path.suffix.lower() == ".lif" for path in converted.rglob("*") if path.is_file())

    detail = client.get(f"/api/projects/{project_id}", headers=headers).json()
    assert len(detail["stacks"]) == 2
    stack = client.get(f"/api/stacks/{detail['stacks'][0]['id']}", headers=headers).json()
    assert stack["pixel_size_x_um"] == pytest.approx(0.5)
    plane = stack["planes"][0]
    tile = client.get(
        f"/api/planes/{plane['id']}/tile",
        params={"level": 0, "x": 0, "y": 0, "width": 32, "height": 32},
        headers=headers,
    )
    assert tile.status_code == 200
    assert tile.headers["content-type"].startswith("image/")

    again = client.post(
        f"/api/projects/{project_id}/lif-import",
        headers=headers,
        json={"lif_path": str(lif)},
    )
    assert again.status_code == 200, again.text
    assert again.json()["registered"] == []
    assert again.json()["stack_count"] == 2


def test_lif_outside_import_roots_is_rejected(lif_env, tmp_path):
    outsider = write_synthetic_lif(
        tmp_path / "outside.lif",
        [dict(name="field_a", luts=LUTS, data=planes_pattern(3, 4, 16, 16))],
    )
    res = lif_env["client"].post(
        "/api/projects/lif",
        headers=lif_env["headers"],
        json={"name": "Outside", "lif_path": str(outsider)},
    )
    assert res.status_code == 403
    assert lif_env["client"].get("/api/projects", headers=lif_env["headers"]).json() == []


def test_lif_import_does_not_replace_svs_project_source(lif_env):
    from PIL import Image

    plane = lif_env["svs"] / "plane_a.tif"
    Image.new("RGB", (64, 64), color=(20, 40, 60)).save(plane)
    created = lif_env["client"].post(
        "/api/projects",
        headers=lif_env["headers"],
        json={"name": "SVS project", "source_folder": str(lif_env["svs"])},
    )
    assert created.status_code == 200, created.text
    project_id = created.json()["id"]
    res = lif_env["client"].post(
        f"/api/projects/{project_id}/lif-import",
        headers=lif_env["headers"],
        json={"lif_path": str(lif_env["lif"])},
    )
    assert res.status_code == 409
    detail = lif_env["client"].get(f"/api/projects/{project_id}", headers=lif_env["headers"]).json()
    assert Path(detail["source_folder"]) == lif_env["svs"].resolve()
    assert detail["stacks"] == []
