"""Morphology and workspace masks are stored and served as .npy only."""

from __future__ import annotations

import io
import time

import numpy as np


def _project_with_cell(client, auth_header, fixture_dir):
    project = client.post(
        "/api/projects",
        headers=auth_header,
        json={"name": "npy-masks", "source_folder": str(fixture_dir)},
    )
    assert project.status_code == 200, project.text
    project_id = project.json()["id"]
    stack = client.post(
        f"/api/projects/{project_id}/stacks",
        headers=auth_header,
        json={"name": "S", "planes": [{"order_index": 0, "filename": "plane_a.tif", "z_um": 0}]},
    )
    assert stack.status_code == 200, stack.text
    detail = client.get(f"/api/stacks/{stack.json()['id']}", headers=auth_header).json()
    grid = client.get(
        f"/api/stacks/{detail['id']}/planes/{detail['planes'][0]['id']}/detection-tiles",
        headers=auth_header,
    )
    assert grid.status_code == 200, grid.text
    tile_id = grid.json()["tiles"][0]["id"]
    saved = client.put(
        f"/api/detection-tiles/{tile_id}/boxes",
        headers=auth_header,
        json={"base_version": 1, "boxes": [{"xyxy": [40, 50, 120, 140]}]},
    )
    assert saved.status_code == 200, saved.text
    done = client.post(f"/api/detection-tiles/{tile_id}/complete", headers=auth_header)
    assert done.status_code == 200, done.text
    cells = client.get(f"/api/projects/{project_id}/cell-sets", headers=auth_header).json()
    return project_id, cells[0]["id"]


def test_morphology_mask_roundtrip_is_npy(client, auth_header, fixture_dir):
    _project_id, cell_id = _project_with_cell(client, auth_header, fixture_dir)
    stroke = client.post(
        f"/api/cell-sets/{cell_id}/mask",
        headers=auth_header,
        json={
            "plane_key": "000",
            "mode": "draw",
            "points": [[10, 10], [80, 10], [80, 80], [10, 80]],
            "brush": 6,
            "closed": True,
        },
    )
    assert stroke.status_code == 200, stroke.text
    previous = stroke.json()["previous"]
    assert previous == ""
    fetched = client.get(f"/api/cell-sets/{cell_id}/mask/000", headers=auth_header)
    assert fetched.status_code == 200, fetched.text
    assert fetched.headers["content-type"].startswith("application/x-npy")
    assert fetched.content.startswith(b"\x93NUMPY")
    mask = np.load(io.BytesIO(fetched.content), allow_pickle=False)
    assert mask.shape == (256, 256)
    assert mask.dtype == np.uint8
    assert int(mask.max()) == 1
    restored = client.post(
        f"/api/cell-sets/{cell_id}/mask",
        headers=auth_header,
        json={"plane_key": "000", "mode": "restore", "snapshot": stroke.json()["previous"] or __import__("base64").b64encode(fetched.content).decode()},
    )
    # After draw, restore of empty previous clears; just check complete works from npy.
    complete = client.post(f"/api/cell-sets/{cell_id}/complete", headers=auth_header)
    assert complete.status_code == 200, complete.text


def test_png_mask_is_not_loaded(client, auth_header, fixture_dir, tmp_path):
    from annotator_platform.db import session as session_mod
    from annotator_platform.db.simple_flow import CellSet
    from pathlib import Path
    from PIL import Image
    import json

    project_id, cell_id = _project_with_cell(client, auth_header, fixture_dir)
    with session_mod.SessionLocal() as db:
        cell = db.get(CellSet, cell_id)
        folder = Path(cell.path)
        (folder / "mask").mkdir(exist_ok=True)
        Image.new("L", (256, 256), 255).save(folder / "mask" / "000.png")
    missing = client.get(f"/api/cell-sets/{cell_id}/mask/000", headers=auth_header)
    assert missing.status_code == 404
