from __future__ import annotations

import time


def test_train_job_local_scheduler(client, auth_header, fixture_dir):
    proj = client.post(
        "/api/projects",
        headers=auth_header,
        json={"name": "J", "source_folder": str(fixture_dir)},
    ).json()
    stack = client.post(
        f"/api/projects/{proj['id']}/stacks",
        headers=auth_header,
        json={
            "name": "S",
            "planes": [{"order_index": 0, "filename": "plane_a.tif", "z_um": 0}],
        },
    ).json()
    plane_id = client.get(f"/api/stacks/{stack['id']}", headers=auth_header).json()[
        "planes"
    ][0]["id"]
    client.post(
        f"/api/stacks/{stack['id']}/ops",
        headers=auth_header,
        json={
            "client_op_id": "j1",
            "base_revision": 0,
            "op_type": "draw_new",
            "payload": {
                "plane_id": plane_id,
                "points": [[10, 10], [50, 10], [50, 50], [10, 50], [11, 10]],
            },
        },
    )
    snap = client.post(
        "/api/snapshots",
        headers=auth_header,
        json={"stack_id": stack["id"], "name": "t1"},
    ).json()

    response = client.post(
        f"/api/projects/{proj['id']}/jobs/train",
        headers=auth_header,
        json={"snapshot_id": snap["id"], "mode": "2.5d", "epochs": 1},
    )
    assert response.status_code == 422
    assert "dataset" in response.json()["detail"]
