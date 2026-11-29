from __future__ import annotations

import os
from pathlib import Path

import pytest
from PIL import Image
from fastapi.testclient import TestClient

# Ensure config resolves to project configs before app import side effects.
ROOT = Path(__file__).resolve().parents[1]
os.chdir(ROOT)


@pytest.fixture()
def fixture_dir(tmp_path, monkeypatch):
    fixtures = tmp_path / "svs_folder"
    fixtures.mkdir()
    # Synthetic multi-plane "SVS" as PNG/TIFF for OpenSlide-less environments
    for i, name in enumerate(["plane_a.tif", "plane_b.tif", "plane_c.tif"]):
        img = Image.new("RGB", (512, 512), color=(40 + i * 30, 20, 60))
        # Draw a simple blob
        for x in range(100 + i * 10, 160 + i * 10):
            for y in range(120, 180):
                img.putpixel((x, y), (220, 180, 40))
        img.save(fixtures / name)
    # Point permitted roots at temp fixtures
    from annotator_platform import config as cfgmod

    monkeypatch.setenv("ANNOTATOR_TEST", "1")
    settings = cfgmod.Settings(
        source=cfgmod.SourceCfg(permitted_roots=[str(fixtures)]),
        storage=cfgmod.StorageCfg(root=str(tmp_path / "storage")),
        database=cfgmod.DatabaseCfg(url=f"sqlite:///{tmp_path / 'test.db'}"),
        auth=cfgmod.AuthCfg(bootstrap_admin_password="test-pass"),
        app=cfgmod.AppCfg(secret_key="test-secret-key-32bytes-minimum!!"),
    )
    cfgmod.set_settings_override(settings)
    yield fixtures
    cfgmod.set_settings_override(None)


@pytest.fixture()
def client(fixture_dir):
    from annotator_platform.db.session import init_db
    from annotator_platform.app import create_app

    init_db(reset=True)
    app = create_app()
    with TestClient(app) as c:
        yield c


@pytest.fixture()
def auth_header(client):
    res = client.post(
        "/api/auth/login", json={"username": "admin", "password": "test-pass"}
    )
    assert res.status_code == 200, res.text
    token = res.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}
