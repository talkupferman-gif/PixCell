"""Integration checks for guided export and concurrent, reversible editing."""

import io
import json
from pathlib import Path
from PIL import Image
import pytest
from test_correctness import setup_stack
from test_recovery import draw


def post_op(client, headers, stack, key, revision, kind, payload):
    response = client.post(
        f"/api/stacks/{stack['id']}/ops",
        headers=headers,
        json={
            "client_op_id": key,
            "base_revision": revision,
            "op_type": kind,
            "payload": payload,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_coverage_undo_redo_does_not_remove_other_regions(
    client, auth_header, fixture_dir
):
    _, stack = setup_stack(client, auth_header, fixture_dir)
    payload = dict(
        plane_id=stack["planes"][0]["id"],
        kind="uncertain",
        x=10,
        y=10,
        width=20,
        height=20,
    )
    first = post_op(client, auth_header, stack, "coverage1", 0, "coverage", payload)
    independent = post_op(
        client, auth_header, stack, "coverage2", 0, "coverage", {**payload, "x": 100}
    )
    assert independent["status"] == "applied"
    overlap = post_op(client, auth_header, stack, "coverage3", 0, "coverage", payload)
    assert overlap["status"] == "conflict"
    url = f"/api/stacks/{stack['id']}"
    undo = client.post(
        f"{url}/ops/{first['op_id']}/inverse",
        headers=auth_header,
        json={"client_op_id": "undo-region"},
    )
    assert undo.status_code == 200, undo.text

    def coverage():
        snapshot = client.post(
            "/api/snapshots",
            headers=auth_header,
            json={"stack_id": stack["id"], "name": "inspect"},
        ).json()
        from annotator_platform.db.session import SessionLocal
        from annotator_platform.db.models import Snapshot

        with SessionLocal() as db:
            return json.loads(
                (
                    Path(db.get(Snapshot, snapshot["id"]).path) / "snapshot.json"
                ).read_text()
            )["coverage"]

    assert [r["x"] for r in coverage()] == [100]
    redo = client.post(
        f"{url}/ops/{undo.json()['op_id']}/inverse",
        headers=auth_header,
        json={"client_op_id": "redo-region"},
    )
    assert redo.status_code == 200, redo.text
    assert sorted(r["x"] for r in coverage()) == [10, 100]
    visible = client.get(
        url + "/annotations",
        headers=auth_header,
        params={
            "plane_id": stack["planes"][0]["id"],
            "x": 90,
            "y": 0,
            "width": 50,
            "height": 50,
        },
    ).json()["coverage"]
    assert [r["x"] for r in visible] == [100]


def test_inverse_is_seen_by_stale_concurrent_edit(client, auth_header, fixture_dir):
    _, stack = setup_stack(client, auth_header, fixture_dir)
    created = draw(client, auth_header, stack)
    cid = created["result"]["cell_id"]
    grade = post_op(
        client, auth_header, stack, "grade", 1, "grade", {"cell_id": cid, "grade": 5}
    )
    client.post(
        f"/api/stacks/{stack['id']}/ops/{grade['op_id']}/inverse",
        headers=auth_header,
        json={"client_op_id": "undo-grade"},
    )
    stale = post_op(
        client, auth_header, stack, "stale", 2, "grade", {"cell_id": cid, "grade": 3}
    )
    assert stale["status"] == "conflict"


def test_conflict_preview_is_read_only_and_revision_guarded(
    client, auth_header, fixture_dir
):
    _, stack = setup_stack(client, auth_header, fixture_dir)
    created = draw(client, auth_header, stack)
    cid = created["result"]["cell_id"]
    post_op(
        client, auth_header, stack, "first", 1, "grade", {"cell_id": cid, "grade": 5}
    )
    conflict = post_op(
        client, auth_header, stack, "second", 1, "grade", {"cell_id": cid, "grade": 3}
    )
    root = f"/api/stacks/{stack['id']}/conflicts/{conflict['op_id']}/preview"
    result = client.get(root, headers=auth_header)
    assert result.status_code == 200, result.text
    meta = result.json()
    assert [meta[name][0]["grade"] for name in ("base", "current", "proposed")] == [
        0,
        5,
        3,
    ]
    assert meta["base_available"]
    for variant in ("base", "current", "proposed"):
        response = client.get(
            root + "/" + variant, params={"expected_revision": 2}, headers=auth_header
        )
        assert response.status_code == 200, response.text
        assert Image.open(io.BytesIO(response.content)).size == tuple(
            meta["bounds_xywh"][2:]
        )
    assert (
        client.get(f"/api/stacks/{stack['id']}", headers=auth_header).json()["revision"]
        == 2
    )
    post_op(
        client,
        auth_header,
        stack,
        "new-edit",
        2,
        "set_notes",
        {"cell_id": cid, "notes": "another edit"},
    )
    assert (
        client.get(
            root + "/proposed", params={"expected_revision": 2}, headers=auth_header
        ).status_code
        == 409
    )
    assert (
        client.post(
            root.removesuffix("/preview") + "/resolve",
            headers=auth_header,
            json={"choice": "apply_proposed", "expected_revision": 2},
        ).status_code
        == 409
    )


def wizard_selections(client, headers, folder):
    selections = []
    projects = []
    for index, split in enumerate(("train", "val")):
        project, stack = setup_stack(client, headers, folder)
        projects.append(project)
        snapshot = client.post(
            "/api/snapshots",
            headers=headers,
            json={"stack_id": stack["id"], "name": "frozen"},
        ).json()
        selections.append(
            {
                "snapshot_id": snapshot["id"],
                "split": split,
                "donor_id": f"donor-{index}",
                "specimen_id": f"specimen-{index}",
                "pixel_size_x_um": 0.25,
                "pixel_size_y_um": 0.25,
                "z_positions_um": [0],
                "modality": "engineered",
                "depth_mode": "projection",
                "depth_evidence": "Synthetic acquisition reviewed for testing",
                "calibration_confirmed": True,
            }
        )
    return projects, selections


def test_proposed_geometry_matches_committed_edit(client, auth_header, fixture_dir):
    import numpy as np

    _, stack = setup_stack(client, auth_header, fixture_dir)
    created = draw(client, auth_header, stack)
    cid = created["result"]["cell_id"]
    post_op(
        client, auth_header, stack, "grade", 1, "grade", {"cell_id": cid, "grade": 5}
    )
    conflict = post_op(
        client,
        auth_header,
        stack,
        "erase",
        1,
        "erase",
        {
            "cell_ids": [cid],
            "plane_id": stack["planes"][0]["id"],
            "points": [[9, 9], [19, 9], [19, 31], [9, 31]],
        },
    )
    root = f"/api/stacks/{stack['id']}"
    preview = f"{root}/conflicts/{conflict['op_id']}/preview"
    meta = client.get(preview, headers=auth_header).json()
    response = client.get(
        preview + "/proposed", params={"expected_revision": 2}, headers=auth_header
    )
    assert response.status_code == 200, response.text
    rendered = np.asarray(Image.open(io.BytesIO(response.content)))
    result = client.post(
        preview.removesuffix("/preview") + "/resolve",
        headers=auth_header,
        json={"choice": "apply_proposed", "expected_revision": 2},
    )
    assert result.status_code == 200, result.text
    cell = client.get(
        root + "/annotations",
        headers=auth_header,
        params={"plane_id": stack["planes"][0]["id"]},
    ).json()["cells"][0]
    mask = cell["mask"]
    x, y, w, h = meta["bounds_xywh"]
    expected = np.zeros((h, w), bool)
    actual = np.load(mask["mask_path"], allow_pickle=False) > 0
    expected[
        mask["y"] - y : mask["y"] - y + mask["height"],
        mask["x"] - x : mask["x"] - x + mask["width"],
    ] = actual
    # Source pixels in this ROI are dark purple; orange tint/edges are brighter.
    assert np.array_equal(rendered[:, :, 0] > 80, expected)


def test_guided_dataset_exports_valid_native_manifests(
    client, auth_header, fixture_dir, monkeypatch
):
    projects, selections = wizard_selections(client, auth_header, fixture_dir)
    from annotator_platform.api import data_jobs

    configs = []

    def queue(db, **kwargs):
        from types import SimpleNamespace

        configs.append(kwargs["config"])
        return SimpleNamespace(id="job", status="queued")

    monkeypatch.setattr(data_jobs, "create_and_submit_job", queue)
    url = f"/api/projects/{projects[0]['id']}"
    assert len(client.get(url + "/dataset-options", headers=auth_header).json()) == 2
    response = client.post(
        url + "/datasets/guided", headers=auth_header, json={"selections": selections}
    )
    assert response.status_code == 200, response.text
    from astroseg.volume_io import StackManifest

    manifests = [
        StackManifest.load(item["manifest_json"]) for item in configs[0]["items"]
    ]
    assert [m.data["split"] for m in manifests] == ["train", "val"]
    assert manifests[0].data["planes"][0]["path"] == str(fixture_dir / "plane_a.tif")
    assert manifests[0].data["depth_review"]["reviewer"] == "admin"


@pytest.mark.parametrize(
    "change",
    [
        "donor_leakage",
        "unreviewed",
        "spacing",
        "depth",
        "foreign_snapshot",
        "bad_matrix",
    ],
)
def test_guided_dataset_rejects_invalid_contract(
    client, auth_header, fixture_dir, change
):
    projects, values = wizard_selections(client, auth_header, fixture_dir)
    if change == "donor_leakage":
        values[1]["donor_id"] = values[0]["donor_id"]
    if change == "unreviewed":
        values[0]["calibration_confirmed"] = False
    if change == "spacing":
        values[0]["pixel_size_x_um"] = 1
    if change == "depth":
        values[0]["z_positions_um"] = [0, 0]
    if change == "foreign_snapshot":
        values[0]["snapshot_id"] = "not-accessible"
    if change == "bad_matrix":
        from annotator_platform.config import get_settings

        path = get_settings().storage_root / "broken.npy"
        path.write_text("not numpy")
        values[0].update(modality="brightfield", stain_matrix=str(path))
    response = client.post(
        f"/api/projects/{projects[0]['id']}/datasets/guided",
        headers=auth_header,
        json={"selections": values},
    )
    assert response.status_code == (403 if change == "foreign_snapshot" else 422), (
        response.text
    )
