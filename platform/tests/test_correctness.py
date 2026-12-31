import importlib.util
import json
from pathlib import Path
import numpy as np
import pytest
from PIL import Image


def setup_stack(client, auth_header, fixture_dir):
    project = client.post(
        "/api/projects",
        headers=auth_header,
        json={"name": "test", "source_folder": str(fixture_dir)},
    ).json()
    stack = client.post(
        f"/api/projects/{project['id']}/stacks",
        headers=auth_header,
        json={
            "name": "S",
            "planes": [{"order_index": 0, "filename": "plane_a.tif", "z_um": 0}],
        },
    ).json()
    detail = client.get(f"/api/stacks/{stack['id']}", headers=auth_header).json()
    return project, detail


def test_no_fake_training(client, auth_header, fixture_dir):
    project, stack = setup_stack(client, auth_header, fixture_dir)
    snapshot = client.post(
        "/api/snapshots",
        headers=auth_header,
        json={"stack_id": stack["id"], "name": "snapshot"},
    ).json()
    result = client.post(
        f"/api/projects/{project['id']}/jobs/train",
        headers=auth_header,
        json={"snapshot_id": snapshot["id"]},
    )
    assert result.status_code == 422
    assert "dataset" in result.json()["detail"]


def test_worker_failure_is_failure(tmp_path):
    from annotator_platform.workers import train_worker, predict_worker

    (tmp_path / "config.json").write_text("{}")
    for worker in (train_worker, predict_worker):
        with pytest.raises(Exception):
            worker.run(tmp_path)
    assert not (tmp_path / "done").exists()
    assert not (tmp_path / "output" / "best.pt").exists()


def test_export_is_sparse_and_no_invented_background(tmp_path):
    from annotator_platform.export.astroseg_export import export_snapshot_to_astroseg
    import zarr

    snap = tmp_path / "snap"
    (snap / "masks").mkdir(parents=True)
    mask = np.zeros((16, 16), np.uint8)
    mask[4:6, 4:6] = 255
    np.save(snap / "masks" / "one.npy", (mask > 0).astype(np.uint8))
    (snap / "snapshot.json").write_text(
        json.dumps(
            {
                "cells": [
                    {
                        "stable_id": "c",
                        "grade": 5,
                        "soma_status": "unknown",
                        "planes": [
                            {"plane_id": "p", "x": 5, "y": 6, "mask": "one.npy"}
                        ],
                    }
                ],
                "coverage": [],
            }
        )
    )
    path = export_snapshot_to_astroseg(
        snap, tmp_path / "labels.zarr", (20, 80000, 100000), {"p": 0}
    )
    root = zarr.open_group(str(path), "r")
    assert root.attrs["complete"]
    assert not root["valid"][0, 6, 5]  # bbox corner was never annotated
    assert root["valid"][0, 10, 9]
    assert not root["valid"][19, 79999, 99999]
    assert sum(f.stat().st_size for f in path.rglob("*") if f.is_file()) < 100000


def test_project_membership_and_websocket(client, auth_header, fixture_dir):
    project, stack = setup_stack(client, auth_header, fixture_dir)
    client.post(
        "/api/auth/users",
        headers=auth_header,
        json={"username": "outsider", "password": "outsider-password"},
    )
    token = client.post(
        "/api/auth/login", json={"username": "outsider", "password": "outsider-password"}
    ).json()["access_token"]
    assert (
        client.get(
            f"/api/stacks/{stack['id']}", headers={"Authorization": "Bearer " + token}
        ).status_code
        == 403
    )
    from starlette.websockets import WebSocketDisconnect

    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f"/ws/stacks/{stack['id']}"):
            pass


def test_snapshot_and_old_blobs_survive_edit(client, auth_header, fixture_dir):
    project, stack = setup_stack(client, auth_header, fixture_dir)
    pid = stack["planes"][0]["id"]
    result = client.post(
        f"/api/stacks/{stack['id']}/ops",
        headers=auth_header,
        json={
            "client_op_id": "one",
            "base_revision": 0,
            "op_type": "draw_new",
            "payload": {
                "plane_id": pid,
                "points": [[10, 10], [30, 10], [30, 30], [10, 30]],
            },
        },
    ).json()
    cid = result["result"]["cell_id"]
    cells = client.get(
        f"/api/stacks/{stack['id']}/annotations",
        params={"plane_id": pid},
        headers=auth_header,
    ).json()["cells"]
    assert cells[0]["grade"] == 0
    old = Path(cells[0]["mask"]["mask_path"])
    data = old.read_bytes()
    client.post(
        f"/api/stacks/{stack['id']}/ops",
        headers=auth_header,
        json={
            "client_op_id": "two",
            "base_revision": 1,
            "op_type": "add_to_cell",
            "payload": {
                "cell_id": cid,
                "plane_id": pid,
                "points": [[40, 40], [50, 40], [50, 50], [40, 50]],
            },
        },
    )
    assert old.read_bytes() == data


def test_pyramid_endpoint(client, auth_header, fixture_dir):
    _, stack = setup_stack(client, auth_header, fixture_dir)
    result = client.get(
        f"/api/planes/{stack['planes'][0]['id']}/pyramid/0/0/0", headers=auth_header
    )
    assert result.status_code == 200
    import io

    assert Image.open(io.BytesIO(result.content)).size == (1, 1)


def test_committed_operations_broadcast(client, auth_header, fixture_dir):
    _, stack = setup_stack(client, auth_header, fixture_dir)
    token = auth_header["Authorization"].split()[1]
    with client.websocket_connect(f"/ws/stacks/{stack['id']}?token={token}") as ws:
        ws.send_json({"type": "hello", "username": "fake"})
        assert ws.receive_json()["users"][0]["username"] == "admin"
        result = client.post(
            f"/api/stacks/{stack['id']}/ops",
            headers=auth_header,
            json={
                "client_op_id": "broadcast",
                "base_revision": 0,
                "op_type": "draw_new",
                "payload": {
                    "plane_id": stack["planes"][0]["id"],
                    "points": [[1, 1], [5, 1], [5, 5], [1, 5]],
                },
            },
        )
        assert result.status_code == 200
        assert ws.receive_json()["type"] == "op_applied"
