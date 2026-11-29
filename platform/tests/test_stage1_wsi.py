from __future__ import annotations


def test_health(client):
    assert client.get("/api/health").json()["ok"] is True


def test_register_project_stack_region_and_tile(client, auth_header, fixture_dir):
    browse = client.post(
        "/api/files/browse",
        headers=auth_header,
        json={"path": str(fixture_dir)},
    )
    assert browse.status_code == 200
    assert len(browse.json()["svs_files"]) == 3

    proj = client.post(
        "/api/projects",
        headers=auth_header,
        json={"name": "Demo", "source_folder": str(fixture_dir)},
    )
    assert proj.status_code == 200
    project_id = proj.json()["id"]

    stack = client.post(
        f"/api/projects/{project_id}/stacks",
        headers=auth_header,
        json={
            "name": "Focal",
            "planes": [
                {"order_index": 0, "filename": "plane_a.tif", "z_um": 0.0},
                {"order_index": 1, "filename": "plane_b.tif", "z_um": 1.5},
                {"order_index": 2, "filename": None, "missing": True, "z_um": 3.0},
                {"order_index": 3, "filename": "plane_c.tif", "z_um": 4.5},
            ],
        },
    )
    assert stack.status_code == 200, stack.text
    stack_id = stack.json()["id"]

    detail = client.get(f"/api/stacks/{stack_id}", headers=auth_header).json()
    assert len(detail["planes"]) == 4
    assert detail["planes"][2]["missing"] is True
    plane_id = detail["planes"][0]["id"]

    tile = client.get(
        f"/api/planes/{plane_id}/tile?level=0&x=0&y=0&width=128&height=128",
        headers=auth_header,
    )
    assert tile.status_code == 200
    assert tile.headers["content-type"] == "image/jpeg"
    assert len(tile.content) > 100

    wr = client.post(
        f"/api/stacks/{stack_id}/work-regions",
        headers=auth_header,
        json={
            "name": "ROI-1",
            "x": 50,
            "y": 50,
            "width": 200,
            "height": 200,
            "plane_ids": [p["id"] for p in detail["planes"] if not p["missing"]],
            "completion_score": 3,
        },
    )
    assert wr.status_code == 200
    detail2 = client.get(f"/api/stacks/{stack_id}", headers=auth_header).json()
    assert len(detail2["work_regions"]) == 1
    assert detail2["work_regions"][0]["width"] == 200
