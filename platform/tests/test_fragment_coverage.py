"""Two-class whole-cell / fragment coverage inside the two-model workflow."""

from __future__ import annotations

import numpy as np
from PIL import Image, ImageDraw

from annotator_platform.services.object_classes import (
    class_from_id,
    class_id,
    normalize_object_class,
)
from annotator_platform.services.stain_proposer import classify_component, propose_from_image


def test_legacy_boxes_default_to_whole_cell():
    assert normalize_object_class(None) == "whole_cell"
    assert normalize_object_class("Fragment") == "fragment"
    assert class_id("fragment") == 1
    assert class_from_id(1) == "fragment"
    assert class_from_id(None) == "whole_cell"


def test_stain_proposer_finds_large_and_small_brown_objects():
    image = Image.new("RGB", (80, 80), (230, 220, 210))
    draw = ImageDraw.Draw(image)
    draw.ellipse((10, 10, 40, 40), fill=(120, 70, 40))
    draw.ellipse((55, 55, 62, 62), fill=(110, 65, 35))
    proposals = propose_from_image(image)
    assert proposals
    classes = {row["object_class"] for row in proposals}
    assert classes <= {"whole_cell", "fragment"}
    assert all(len(row["xyxy"]) == 4 for row in proposals)
    assert classify_component(200, 0.9, 0.2) == "whole_cell"
    assert classify_component(20, 0.9, 0.2) == "fragment"


def test_fragment_boxes_export_and_coverage(tmp_path):
    from annotator_platform.config import Settings, set_settings_override
    from annotator_platform.db import session as session_mod
    from annotator_platform.db.models import Project, ProjectMember, Role, SourceStack, StackPlane, User
    from fastapi.testclient import TestClient
    from annotator_platform.app import create_app
    from sqlalchemy import select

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
    token = client.post(
        "/api/auth/login", json={"username": "admin", "password": "simple-flow-test-pass"}
    ).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    grid = client.get(
        f"/api/stacks/{stack_id}/planes/{plane_ids[1]}/detection-tiles?tile_size=512&overlap=64",
        headers=headers,
    )
    assert grid.status_code == 200, grid.text
    tile_id = grid.json()["tiles"][0]["id"]

    saved = client.put(
        f"/api/detection-tiles/{tile_id}/boxes",
        headers=headers,
        json={
            "base_version": 1,
            "boxes": [
                {"xyxy": [40, 50, 120, 140], "object_class": "whole_cell"},
                {"xyxy": [180, 60, 210, 90], "object_class": "fragment"},
            ],
        },
    )
    assert saved.status_code == 200, saved.text
    classes = sorted(box["object_class"] for box in saved.json()["boxes"])
    assert classes == ["fragment", "whole_cell"]

    proposed = client.post(f"/api/detection-tiles/{tile_id}/propose-stain", headers=headers)
    assert proposed.status_code == 200, proposed.text
    assert proposed.json()["proposer"] == "frozen-dab-connected-components"

    done = client.post(f"/api/detection-tiles/{tile_id}/complete", headers=headers)
    assert done.status_code == 200, done.text
    exported = done.json()["exported_cell_sets"]
    assert sorted(row["object_class"] for row in exported) == ["fragment", "whole_cell"]

    cells = client.get(f"/api/projects/{project_id}/cell-sets", headers=headers).json()
    assert {row["object_class"] for row in cells} == {"fragment", "whole_cell"}

    coverage = client.get(f"/api/projects/{project_id}/coverage", headers=headers)
    assert coverage.status_code == 200, coverage.text
    summary = coverage.json()
    assert summary["whole_cell_count"] == 1
    assert summary["fragment_count"] == 1
    set_settings_override(None)


def test_dab_mask_is_boolean():
    rgb = np.zeros((16, 16, 3), dtype=np.uint8)
    rgb[4:12, 4:12] = (130, 70, 40)
    from annotator_platform.services.stain_proposer import dab_mask

    mask = dab_mask(rgb)
    assert mask.dtype == bool
    assert mask.any()
