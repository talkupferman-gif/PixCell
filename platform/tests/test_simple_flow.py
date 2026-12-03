"""Regression tests for the simple two-model annotation path."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from PIL import Image

from annotator_platform.services.detection_tiles import build_tile_grid
from annotator_platform.services.cell_export import validate_imported_cell_folder


def test_tight_bbox_crop_pads_to_fixed_size(tmp_path: Path):
    from annotator_platform.db.models import StackPlane
    from annotator_platform.services.cell_export import tight_bbox_crop
    from annotator_platform.services import slides as slides_mod

    img_path = tmp_path / "plane.png"
    Image.new("RGB", (200, 200), (10, 20, 30)).save(img_path)
    # Paint a bright box region so we can detect paste location.
    with Image.open(img_path) as im:
        im = im.convert("RGB")
        for y in range(40, 70):
            for x in range(50, 90):
                im.putpixel((x, y), (200, 0, 0))
        im.save(img_path)

    plane = StackPlane(
        id="p",
        stack_id="s",
        order_index=0,
        absolute_path=str(img_path),
        width=200,
        height=200,
        levels=1,
    )
    # Reset singleton so it uses default OpenSlide/Pillow path.
    slides_mod._slide_service = None
    info = tight_bbox_crop(plane, (50, 40, 90, 70), size=128, pad=255)
    out = info["image"]
    assert out.size == (128, 128)
    # Corners should be pad (outside the pasted bbox content).
    assert out.getpixel((0, 0)) == (255, 255, 255)
    px, py = info["paste_xy"]
    # Inside pasted content should be the red fill.
    assert out.getpixel((px + 5, py + 5)) == (200, 0, 0)
    assert info["content_wh"] == [40, 30]
    assert info["source_bbox_xyxy"] == [50, 40, 90, 70]


def test_tile_grid_overlap_and_edges():
    tiles = build_tile_grid(10000, 5000, tile_size=4096, overlap=512)
    assert tiles[0].x == 0 and tiles[0].y == 0
    assert tiles[-1].x + tiles[-1].width == 10000
    assert tiles[-1].y + tiles[-1].height == 5000
    # Overlapping neighbors share pixels.
    by_row = [t for t in tiles if t.row == 0]
    assert by_row[1].x < by_row[0].x + by_row[0].width


def test_tile_grid_small_plane_is_single_tile():
    tiles = build_tile_grid(800, 600, tile_size=4096, overlap=512)
    assert len(tiles) == 1
    assert tiles[0].width == 800 and tiles[0].height == 600


def test_import_single_plane_cell_folder(tmp_path: Path):
    folder = tmp_path / "cell_a"
    folder.mkdir()
    Image.new("RGB", (128, 128), (200, 180, 160)).save(folder / "plane.png")
    meta = validate_imported_cell_folder(folder)
    assert meta["crop_size"] == 128
    assert "000" in meta["planes"]
    assert (folder / "images" / "000.png").is_file()
    assert (folder / "meta.json").is_file()


def test_import_rejects_mismatched_sizes(tmp_path: Path):
    folder = tmp_path / "bad"
    folder.mkdir()
    Image.new("RGB", (64, 64), 0).save(folder / "a.png")
    Image.new("RGB", (128, 128), 0).save(folder / "b.png")
    with pytest.raises(ValueError, match="same size"):
        validate_imported_cell_folder(folder)


def test_simple_flow_api_smoke(tmp_path, monkeypatch):
    from annotator_platform.config import Settings, set_settings_override
    from annotator_platform import db as dbpkg
    from annotator_platform.db import session as session_mod
    from annotator_platform.db.models import Project, ProjectMember, Role, SourceStack, StackPlane, User
    from fastapi.testclient import TestClient
    from annotator_platform.app import create_app

    storage = tmp_path / "storage"
    db_path = tmp_path / "t.db"
    fixtures = tmp_path / "fixtures"
    fixtures.mkdir()
    Image.new("RGB", (1200, 900), (210, 190, 170)).save(fixtures / "p0.png")
    Image.new("RGB", (1200, 900), (200, 180, 160)).save(fixtures / "p1.png")
    Image.new("RGB", (1200, 900), (190, 170, 150)).save(fixtures / "p2.png")

    settings = Settings(
        database={"url": f"sqlite:///{db_path}"},
        storage={"root": str(storage)},
        source={"permitted_roots": [str(fixtures)]},
        app={"secret_key": "test-secret-key-32bytes-minimum!!", "cors_origins": ["http://test"]},
        auth={"bootstrap_admin_password": "simple-flow-test-pass"},
        scheduler={"adapter": "local"},
    )
    set_settings_override(settings)
    session_mod.init_db(reset=True)
    assert session_mod.SessionLocal is not None
    from sqlalchemy import select

    with session_mod.SessionLocal() as db:
        user = db.scalar(select(User).where(User.username == "admin"))
        assert user is not None
        project = Project(name="P", source_folder=str(fixtures))
        db.add(project)
        db.flush()
        db.add(ProjectMember(project_id=project.id, user_id=user.id, role=Role.owner))
        stack = SourceStack(project_id=project.id, name="S")
        db.add(stack)
        db.flush()
        for i, name in enumerate(["p0.png", "p1.png", "p2.png"]):
            db.add(
                StackPlane(
                    stack_id=stack.id,
                    order_index=i,
                    filename=name,
                    absolute_path=str(fixtures / name),
                    width=1200,
                    height=900,
                    levels=1,
                    z_um=float(i),
                )
            )
        db.commit()
        project_id, stack_id = project.id, stack.id
        plane_ids = [
            p.id
            for p in db.scalars(
                select(StackPlane).where(StackPlane.stack_id == stack_id).order_by(StackPlane.order_index)
            ).all()
        ]

    app = create_app()
    client = TestClient(app)
    token = client.post("/api/auth/login", json={"username": "admin", "password": "simple-flow-test-pass"}).json()[
        "access_token"
    ]
    headers = {"Authorization": f"Bearer {token}"}

    grid = client.get(
        f"/api/stacks/{stack_id}/planes/{plane_ids[1]}/detection-tiles?tile_size=512&overlap=64",
        headers=headers,
    )
    assert grid.status_code == 200, grid.text
    tiles = grid.json()["tiles"]
    assert len(tiles) >= 1
    tile_id = tiles[0]["id"]

    saved = client.put(
        f"/api/detection-tiles/{tile_id}/boxes",
        headers=headers,
        json={
            "base_version": 1,
            "boxes": [{"xyxy": [40, 50, 120, 140]}],
        },
    )
    assert saved.status_code == 200, saved.text
    assert len(saved.json()["boxes"]) == 1

    done = client.post(f"/api/detection-tiles/{tile_id}/complete", headers=headers)
    assert done.status_code == 200, done.text
    exported = done.json()["exported_cell_sets"]
    assert len(exported) == 1
    assert exported[0]["plane_count"] >= 1
    assert exported[0]["crop_size"] == 256

    cells = client.get(f"/api/projects/{project_id}/cell-sets", headers=headers).json()
    cell_id = cells[0]["id"]
    stroke = client.post(
        f"/api/cell-sets/{cell_id}/mask",
        headers=headers,
        json={
            "plane_key": "000",
            "mode": "draw",
            "points": [[10, 10], [80, 10], [80, 80], [10, 80]],
            "brush": 6,
            "closed": True,
        },
    )
    assert stroke.status_code == 200, stroke.text
    complete = client.post(f"/api/cell-sets/{cell_id}/complete", headers=headers)
    assert complete.status_code == 200, complete.text

    # Dataset builders (no GPU job)
    from annotator_platform.services.simple_datasets import (
        build_detector_dataset,
        build_segmenter_dataset,
    )

    with session_mod.SessionLocal() as db:
        det = build_detector_dataset(db, project_id, [tile_id], val_fraction=0)
        seg, depth = build_segmenter_dataset(db, project_id, [cell_id], val_fraction=0)
    assert det.is_file()
    assert seg.is_file()
    assert depth in {1, 3}
    meta = json.loads(det.read_text())
    assert meta["format"] == "astroseg-cascade-dataset"
    set_settings_override(None)
