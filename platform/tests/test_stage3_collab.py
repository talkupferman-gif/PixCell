from __future__ import annotations


def _square(x0, y0, size=30):
    return [
        [x0, y0],
        [x0 + size, y0],
        [x0 + size, y0 + size],
        [x0, y0 + size],
        [x0 + 1, y0],
    ]


def test_conflict_and_snapshot(client, auth_header, fixture_dir):
    proj = client.post(
        "/api/projects",
        headers=auth_header,
        json={"name": "C", "source_folder": str(fixture_dir)},
    ).json()
    stack = client.post(
        f"/api/projects/{proj['id']}/stacks",
        headers=auth_header,
        json={
            "name": "S",
            "planes": [{"order_index": 0, "filename": "plane_a.tif", "z_um": 0}],
        },
    ).json()
    stack_id = stack["id"]
    plane_id = client.get(f"/api/stacks/{stack_id}", headers=auth_header).json()[
        "planes"
    ][0]["id"]

    a = client.post(
        f"/api/stacks/{stack_id}/ops",
        headers=auth_header,
        json={
            "client_op_id": "c1",
            "base_revision": 0,
            "op_type": "draw_new",
            "payload": {"plane_id": plane_id, "points": _square(10, 10)},
        },
    ).json()
    cell_id = a["result"]["cell_id"]
    rev = a["result_revision"]

    # User A grades
    client.post(
        f"/api/stacks/{stack_id}/ops",
        headers=auth_header,
        json={
            "client_op_id": "c2",
            "base_revision": rev,
            "op_type": "grade",
            "payload": {"cell_id": cell_id, "grade": 5},
        },
    )

    # Stale base_revision on same cell → conflict
    conflict = client.post(
        f"/api/stacks/{stack_id}/ops",
        headers=auth_header,
        json={
            "client_op_id": "c3",
            "base_revision": rev,  # stale
            "op_type": "grade",
            "payload": {"cell_id": cell_id, "grade": 1},
        },
    ).json()
    assert conflict["status"] == "conflict"

    snap = client.post(
        "/api/snapshots",
        headers=auth_header,
        json={"stack_id": stack_id, "name": "freeze1", "notes": "test"},
    ).json()
    assert snap["revision"] >= 1

    # Independent new cell with stale base should still merge (no conflict)
    ok = client.post(
        f"/api/stacks/{stack_id}/ops",
        headers=auth_header,
        json={
            "client_op_id": "c4",
            "base_revision": 0,
            "op_type": "draw_new",
            "payload": {"plane_id": plane_id, "points": _square(200, 200)},
        },
    ).json()
    assert ok["status"] == "applied"
