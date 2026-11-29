from __future__ import annotations

import numpy as np


def _square(x0, y0, size=40):
    return [
        [x0, y0],
        [x0 + size, y0],
        [x0 + size, y0 + size],
        [x0, y0 + size],
        [x0 + 1, y0],
    ]


def _setup_stack(client, auth_header, fixture_dir):
    proj = client.post(
        "/api/projects",
        headers=auth_header,
        json={"name": "Ann", "source_folder": str(fixture_dir)},
    ).json()
    stack = client.post(
        f"/api/projects/{proj['id']}/stacks",
        headers=auth_header,
        json={
            "name": "S",
            "planes": [
                {"order_index": 0, "filename": "plane_a.tif", "z_um": 0},
                {"order_index": 1, "filename": "plane_b.tif", "z_um": 1},
            ],
        },
    ).json()
    detail = client.get(f"/api/stacks/{stack['id']}", headers=auth_header).json()
    return proj["id"], stack["id"], detail["planes"][0]["id"], detail["planes"][1]["id"]


def test_overlapping_masks_and_grades(client, auth_header, fixture_dir):
    _, stack_id, p0, p1 = _setup_stack(client, auth_header, fixture_dir)
    a = client.post(
        f"/api/stacks/{stack_id}/ops",
        headers=auth_header,
        json={
            "client_op_id": "op1",
            "base_revision": 0,
            "op_type": "draw_new",
            "payload": {"plane_id": p0, "points": _square(10, 10), "grade": 5},
        },
    ).json()
    assert a["status"] == "applied"
    cell_a = a["result"]["cell_id"]

    b = client.post(
        f"/api/stacks/{stack_id}/ops",
        headers=auth_header,
        json={
            "client_op_id": "op2",
            "base_revision": a["result_revision"],
            "op_type": "draw_new",
            "payload": {"plane_id": p0, "points": _square(25, 25), "grade": 4},
        },
    ).json()
    assert b["status"] == "applied"
    cell_b = b["result"]["cell_id"]

    # Add second plane to cell_a (3D identity)
    c = client.post(
        f"/api/stacks/{stack_id}/ops",
        headers=auth_header,
        json={
            "client_op_id": "op3",
            "base_revision": b["result_revision"],
            "op_type": "add_to_cell",
            "payload": {"cell_id": cell_a, "plane_id": p1, "points": _square(12, 12)},
        },
    ).json()
    assert c["status"] == "applied"

    g = client.post(
        f"/api/stacks/{stack_id}/ops",
        headers=auth_header,
        json={
            "client_op_id": "op4",
            "base_revision": c["result_revision"],
            "op_type": "grade",
            "payload": {"cell_id": cell_a, "grade": 3},
        },
    ).json()
    assert g["status"] == "applied"

    anns = client.get(
        f"/api/stacks/{stack_id}/annotations?plane_id={p0}&x=0&y=0&width=200&height=200",
        headers=auth_header,
    ).json()
    assert len(anns["cells"]) == 2
    by_id = {c["id"]: c for c in anns["cells"]}
    assert by_id[cell_a]["grade"] == 3
    assert by_id[cell_b]["grade"] == 4

    # Branch trace
    br = client.post(
        f"/api/stacks/{stack_id}/ops",
        headers=auth_header,
        json={
            "client_op_id": "op5",
            "base_revision": g["result_revision"],
            "op_type": "branch_trace",
            "payload": {
                "cell_id": cell_a,
                "plane_id": p0,
                "centerline": [[15, 15], [80, 20], [120, 40]],
                "radii": [2, 2, 2],
            },
        },
    ).json()
    assert br["status"] == "applied"


def test_idempotent_op_replay(client, auth_header, fixture_dir):
    _, stack_id, p0, _ = _setup_stack(client, auth_header, fixture_dir)
    body = {
        "client_op_id": "same-id",
        "base_revision": 0,
        "op_type": "draw_new",
        "payload": {"plane_id": p0, "points": _square(5, 5)},
    }
    r1 = client.post(
        f"/api/stacks/{stack_id}/ops", headers=auth_header, json=body
    ).json()
    r2 = client.post(
        f"/api/stacks/{stack_id}/ops", headers=auth_header, json=body
    ).json()
    assert r1["status"] == "applied"
    assert r2.get("replayed") is True
