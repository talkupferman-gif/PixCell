"""Commit, delete and undo of Stage-1 detector boxes at tile and stack level.

The detector run is faked: a finished job row plus a ``boxes.sqlite`` written in the same
layout the worker produces. Tiles A (x 0-600) and B (x 500-1100) overlap by 100 px.
"""

from __future__ import annotations

import json
import sqlite3
from types import SimpleNamespace

import pytest
from sqlalchemy import select

# (id, x0, y0, x1, y1, score)
PROPOSALS = [
    (1, 100, 100, 140, 140, 0.90),  # A
    (2, 200, 200, 240, 240, 0.60),  # A
    (3, 300, 300, 340, 340, 0.30),  # A, under the default threshold
    (4, 540, 100, 580, 140, 0.80),  # centre x=560 lies in the overlap, nearer B's centre
    (5, 700, 100, 740, 140, 0.70),  # B
]


def _db():
    from annotator_platform.db import session

    return session.SessionLocal()


def _centre(box):
    return [(box[0] + box[2]) / 2, (box[1] + box[3]) / 2]


def _write_store(path, proposals):
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE raw(id INTEGER PRIMARY KEY, window TEXT, x0,y0,x1,y1,score REAL);
        CREATE TABLE processed(window TEXT PRIMARY KEY);
        CREATE TABLE completed(tile TEXT PRIMARY KEY);
        CREATE VIRTUAL TABLE spatial USING rtree(id,x0,x1,y0,y1);
        CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT);
        """
    )
    for ident, x0, y0, x1, y1, score in proposals:
        conn.execute("insert into raw values(?,?,?,?,?,?,?)", (ident, "w", x0, y0, x1, y1, score))
        conn.execute("insert into spatial values(?,?,?,?,?)", (ident, x0, x1, y0, y1))
    conn.commit()
    conn.close()


@pytest.fixture()
def world(client, auth_header, fixture_dir, tmp_path):
    from annotator_platform.db.models import Job, JobStatus, User
    from annotator_platform.db.simple_flow import DetectionTile

    project = client.post(
        "/api/projects", headers=auth_header, json={"name": "Bulk", "source_folder": str(fixture_dir)}
    ).json()
    stack = client.post(
        f"/api/projects/{project['id']}/stacks",
        headers=auth_header,
        json={"name": "S", "planes": [{"order_index": 0, "filename": "plane_a.tif", "z_um": 0}]},
    ).json()
    stack = client.get(f"/api/stacks/{stack['id']}", headers=auth_header).json()
    plane = stack["planes"][0]
    with _db() as db:
        admin = db.scalar(select(User.id).where(User.username == "admin"))
        tiles = {}
        for name, col, x in (("A", 0, 0), ("B", 1, 500)):
            tile = DetectionTile(
                stack_id=stack["id"], plane_id=plane["id"], col=col, row=0, x=x, y=0,
                width=600, height=600, tile_size=600, overlap=100,
            )
            db.add(tile)
            db.flush()
            tiles[name] = tile.id
        out = tmp_path / "run" / "output"
        out.mkdir(parents=True)
        _write_store(out / "boxes.sqlite", PROPOSALS)
        config = dict(
            action="cellfinder_detect", model_name="fake", family="yolo11", scope="plane",
            stack_id=stack["id"], plane_id=plane["id"],
            tiles=[[tiles["A"], [0, 0, 600, 600]], [tiles["B"], [500, 0, 600, 600]]],
        )
        job = Job(
            project_id=project["id"], kind="predict", status=JobStatus.completed, created_by=admin,
            config_json=json.dumps(config), output_path=str(out),
        )
        db.add(job)
        db.commit()
        job_id = job.id
    return SimpleNamespace(
        project=project["id"], stack=stack["id"], plane=plane["id"], tiles=tiles, job=job_id,
        headers=auth_header, client=client, root=tmp_path,
    )


def tile_url(w, name, action):
    return f"/api/detection-tiles/{w.tiles[name]}/detector-runs/{w.job}/{action}"


def stack_url(w, action):
    return f"/api/stacks/{w.stack}/detector-runs/{w.job}/{action}"


def get_tile(w, name):
    res = w.client.get(f"/api/detection-tiles/{w.tiles[name]}", headers=w.headers)
    assert res.status_code == 200, res.text
    return res.json()


def summary(w, threshold=0.4):
    res = w.client.get(stack_url(w, "summary"), params={"threshold": threshold}, headers=w.headers)
    assert res.status_code == 200, res.text
    return res.json()


def post(w, url, **body):
    if url.startswith("/api/detection-tiles/") and url.endswith("/commit") and "version" not in body:
        # The tile editor always sends the version it is showing.
        tile_id = url.split("/")[3]
        body["version"] = w.client.get(f"/api/detection-tiles/{tile_id}", headers=w.headers).json()["version"]
    return w.client.post(url, headers=w.headers, json=body)


def set_complete(w, name, complete=True):
    from annotator_platform.db.simple_flow import DetectionTile

    with _db() as db:
        db.get(DetectionTile, w.tiles[name]).complete = complete
        db.commit()


def hand_box(w, name, xyxy):
    """Draw a box the ordinary way; xyxy is tile-local."""
    tile = get_tile(w, name)
    res = w.client.put(
        f"/api/detection-tiles/{w.tiles[name]}/boxes",
        headers=w.headers,
        json={"base_version": tile["version"], "boxes": [*tile["boxes"], {"xyxy": xyxy}]},
    )
    assert res.status_code == 200, res.text
    return res.json()


# --- listing and summary -------------------------------------------------------------


def test_plane_runs_lists_the_saved_run(world):
    rows = world.client.get(
        f"/api/stacks/{world.stack}/planes/{world.plane}/detector-runs", headers=world.headers
    ).json()
    assert [(r["id"], r["status"], r["total"], r["family"]) for r in rows] == [
        (world.job, "completed", 2, "yolo11")
    ]
    menu = world.client.get(
        f"/api/stacks/{world.stack}/planes/{world.plane}/detector-runs?names_only=true",
        headers=world.headers,
    ).json()
    assert menu == [{key: rows[0][key] for key in ("id", "name", "status", "scope", "created_at")}]


def test_summary_counts_pending_by_owner_tile(world):
    data = summary(world)
    assert data["ready"] and data["status"] == "completed"
    assert data["pending"] == 4
    assert data["tiles"][world.tiles["A"]]["pending"] == 2
    # Proposal 4 is centred in the overlap but belongs to the nearer tile, B.
    assert data["tiles"][world.tiles["B"]]["pending"] == 2
    assert summary(world, 0.25)["pending"] == 5
    assert summary(world, 0.95)["pending"] == 0


def test_summary_for_one_tile(world):
    res = world.client.get(
        stack_url(world, "summary"), params={"threshold": 0.4, "tile": world.tiles["B"]}, headers=world.headers
    ).json()
    assert list(res["tiles"]) == [world.tiles["B"]]
    assert res["pending"] == 2


# --- tile level ----------------------------------------------------------------------


def test_tile_commit_makes_ordinary_boxes_centred_on_the_box(world):
    version = get_tile(world, "A")["version"]
    out = post(world, tile_url(world, "A", "commit"), threshold=0.4, version=version).json()
    assert out["committed"] == 2 and out["duplicates"] == 0
    boxes = get_tile(world, "A")["boxes"]
    assert sorted(b["xyxy"] for b in boxes) == [[100, 100, 140, 140], [200, 200, 240, 240]]
    for box in boxes:
        assert box["target_xy"] == _centre(box["xyxy"])
        assert box["source_run"] == world.job and not box.get("deleted")
    assert get_tile(world, "B")["boxes"] == []
    data = summary(world)
    assert data["tiles"][world.tiles["A"]] == dict(pending=0, committed=2, discarded=0)
    assert data["tiles"][world.tiles["B"]]["pending"] == 2


def test_repeating_a_commit_adds_nothing(world):
    url = tile_url(world, "A", "commit")
    assert post(world, url, threshold=0.4).json()["committed"] == 2
    again = post(world, url, threshold=0.4).json()
    assert again["committed"] == 0 and again["duplicates"] == 0
    assert len(get_tile(world, "A")["boxes"]) == 2


def test_duplicates_of_existing_boxes_are_discarded_and_counted(world):
    hand_box(world, "A", [202, 202, 242, 242])
    out = post(world, tile_url(world, "A", "commit"), threshold=0.4).json()
    assert out["committed"] == 1 and out["duplicates"] == 1
    assert len(get_tile(world, "A")["boxes"]) == 2
    data = summary(world)["tiles"][world.tiles["A"]]
    assert data["pending"] == 0 and data["discarded"] == 1 and data["committed"] == 1


def test_duplicates_are_found_against_the_neighbour_tile(world):
    # Proposal 4 belongs to B, but a box drawn on A already covers it.
    hand_box(world, "A", [541, 101, 581, 141])
    out = post(world, tile_url(world, "B", "commit"), threshold=0.4).json()
    assert out["committed"] == 1 and out["duplicates"] == 1
    assert [b["xyxy"] for b in get_tile(world, "B")["boxes"]] == [[200, 100, 240, 140]]


def test_tile_discard_removes_only_this_tile(world):
    out = post(world, tile_url(world, "A", "discard"), threshold=0.4).json()
    assert out["discarded"] == 2
    data = summary(world)
    assert data["pending"] == 2 and data["tiles"][world.tiles["A"]]["discarded"] == 2
    assert post(world, tile_url(world, "A", "commit"), threshold=0.4).json()["committed"] == 0
    assert get_tile(world, "A")["boxes"] == []


def test_tile_undo_removes_committed_boxes_and_keeps_hand_boxes(world):
    hand_box(world, "A", [400, 400, 450, 450])
    post(world, tile_url(world, "A", "commit"), threshold=0.4)
    assert len(get_tile(world, "A")["boxes"]) == 3
    out = post(world, tile_url(world, "A", "undo-commit")).json()
    assert out["removed"] == 2
    assert [b["xyxy"] for b in get_tile(world, "A")["boxes"]] == [[400, 400, 450, 450]]
    assert summary(world)["tiles"][world.tiles["A"]]["pending"] == 2


def test_stale_version_is_a_conflict(world):
    version = get_tile(world, "A")["version"]
    hand_box(world, "A", [400, 400, 450, 450])
    res = post(world, tile_url(world, "A", "commit"), threshold=0.4, version=version)
    assert res.status_code == 409
    assert len(get_tile(world, "A")["boxes"]) == 1


def test_complete_tile_refuses_commit_but_not_discard(world):
    set_complete(world, "A")
    assert post(world, tile_url(world, "A", "commit"), threshold=0.4).status_code == 409
    assert post(world, tile_url(world, "A", "undo-commit")).status_code == 409
    assert post(world, tile_url(world, "A", "discard"), threshold=0.4).json()["discarded"] == 2


def test_tile_must_belong_to_the_run_plane(world):
    from annotator_platform.db.simple_flow import DetectionTile
    from annotator_platform.db.models import StackPlane

    with _db() as db:
        other = StackPlane(stack_id=world.stack, order_index=1, filename="other.tif", z_um=1)
        db.add(other)
        db.flush()
        tile = DetectionTile(
            stack_id=world.stack, plane_id=other.id, col=0, row=0, x=0, y=0,
            width=100, height=100, tile_size=100, overlap=0,
        )
        db.add(tile)
        db.commit()
        tile_id = tile.id
    res = post(world, f"/api/detection-tiles/{tile_id}/detector-runs/{world.job}/commit", threshold=0.4)
    assert res.status_code == 422


# --- stack level ---------------------------------------------------------------------


def test_stack_commit_covers_every_tile_once(world):
    out = post(world, stack_url(world, "commit"), threshold=0.4).json()
    assert out["committed"] == 4 and out["duplicates"] == 0 and out["tiles_changed"] == 2
    a = sorted(b["xyxy"] for b in get_tile(world, "A")["boxes"])
    b = sorted(b["xyxy"] for b in get_tile(world, "B")["boxes"])
    # Tile-local coordinates: B starts at x=500.
    assert a == [[100, 100, 140, 140], [200, 200, 240, 240]]
    assert b == [[40, 100, 80, 140], [200, 100, 240, 140]]
    assert summary(world)["pending"] == 0


def test_collision_with_another_writer_redoes_the_tiles_one_by_one(world, monkeypatch):
    from sqlalchemy.exc import IntegrityError

    from annotator_platform.services import detector_results as results

    real = results._stage_tile
    calls = []

    def flaky(*args, **kwargs):
        calls.append(args[2])
        if len(calls) == 2:  # the second tile collides after the first was staged
            raise IntegrityError("collision", None, None)
        return real(*args, **kwargs)

    monkeypatch.setattr(results, "_stage_tile", flaky)
    out = post(world, stack_url(world, "commit"), threshold=0.4).json()
    assert out["committed"] == 4 and out["conflicts"] == 0 and out["tiles_changed"] == 2
    assert len(get_tile(world, "A")["boxes"]) == 2 and len(get_tile(world, "B")["boxes"]) == 2
    assert summary(world)["pending"] == 0


def test_stack_commit_respects_the_threshold(world):
    out = post(world, stack_url(world, "commit"), threshold=0.75).json()
    assert out["committed"] == 2
    assert len(get_tile(world, "A")["boxes"]) == 1 and len(get_tile(world, "B")["boxes"]) == 1
    assert summary(world)["pending"] == 2


def test_stack_commit_skips_complete_tiles_and_says_so(world):
    set_complete(world, "B")
    out = post(world, stack_url(world, "commit"), threshold=0.4).json()
    assert out["committed"] == 2
    assert out["complete_tiles"] == 1 and out["skipped_complete"] == 2
    assert get_tile(world, "B")["boxes"] == []
    assert summary(world)["tiles"][world.tiles["B"]]["pending"] == 2


def test_stack_discard_then_commit_does_nothing(world):
    assert post(world, stack_url(world, "discard"), threshold=0.4).json()["discarded"] == 4
    assert summary(world)["pending"] == 0
    assert post(world, stack_url(world, "commit"), threshold=0.4).json()["committed"] == 0
    # The one under the threshold was never touched.
    assert summary(world, 0.25)["pending"] == 1


def test_stack_undo_returns_proposals_to_pending(world):
    post(world, stack_url(world, "commit"), threshold=0.4)
    out = post(world, stack_url(world, "undo-commit")).json()
    assert out["removed"] == 4
    assert get_tile(world, "A")["boxes"] == [] and get_tile(world, "B")["boxes"] == []
    assert summary(world)["pending"] == 4
    assert post(world, stack_url(world, "commit"), threshold=0.4).json()["committed"] == 4


def test_stack_undo_keeps_boxes_on_complete_tiles(world):
    post(world, stack_url(world, "commit"), threshold=0.4)
    set_complete(world, "A")
    out = post(world, stack_url(world, "undo-commit")).json()
    assert out["removed"] == 2 and out["complete_tiles"] == 1 and out["skipped_complete"] == 2
    assert len(get_tile(world, "A")["boxes"]) == 2


def test_unfinished_run_cannot_be_committed(world):
    from annotator_platform.db.models import Job, JobStatus

    with _db() as db:
        db.get(Job, world.job).status = JobStatus.running
        db.commit()
    assert post(world, stack_url(world, "commit"), threshold=0.4).status_code == 409
    assert post(world, tile_url(world, "A", "discard"), threshold=0.4).status_code == 409
    data = summary(world)
    assert data["ready"] is False and data["pending"] == 0


def test_run_from_another_stack_is_not_found(world, auth_header, client):
    other = client.post(
        f"/api/projects/{world.project}/stacks",
        headers=auth_header,
        json={"name": "Other", "planes": [{"order_index": 0, "filename": "plane_a.tif", "z_um": 0}]},
    ).json()
    res = client.post(
        f"/api/stacks/{other['id']}/detector-runs/{world.job}/commit", headers=auth_header, json={}
    )
    assert res.status_code == 404


def test_threshold_is_validated(world):
    assert post(world, stack_url(world, "commit"), threshold=0.01).status_code == 422
    assert post(world, stack_url(world, "commit"), threshold=1.5).status_code == 422


# --- committed boxes behave like hand-made ones -----------------------------------------


def test_committed_box_can_be_edited_and_deleted_like_a_hand_box(world):
    post(world, tile_url(world, "A", "commit"), threshold=0.4)
    tile = get_tile(world, "A")
    boxes = [dict(b) for b in tile["boxes"]]
    boxes[0]["xyxy"] = [110, 110, 170, 150]
    boxes[0]["target_xy"] = [999, 999]  # a stale or invented target is ignored
    boxes[1]["deleted"] = True
    saved = world.client.put(
        f"/api/detection-tiles/{world.tiles['A']}/boxes",
        headers=world.headers,
        json={"base_version": tile["version"], "boxes": boxes},
    )
    assert saved.status_code == 200, saved.text
    (box,) = saved.json()["boxes"]
    assert box["xyxy"] == [110, 110, 170, 150]
    assert box["target_xy"] == [140, 130]


def test_hand_drawn_box_target_is_its_centre(world):
    tile = hand_box(world, "A", [10, 20, 50, 100])
    assert tile["boxes"][0]["target_xy"] == [30, 60]
    # Moving it moves the target with it.
    box = dict(tile["boxes"][0], xyxy=[20, 20, 60, 100])
    moved = world.client.put(
        f"/api/detection-tiles/{world.tiles['A']}/boxes",
        headers=world.headers,
        json={"base_version": tile["version"], "boxes": [box]},
    ).json()
    assert moved["boxes"][0]["target_xy"] == [40, 60]


def test_old_off_centre_target_survives_until_the_box_moves(world):
    from annotator_platform.db.simple_flow import DetectionTile

    with _db() as db:
        db.get(DetectionTile, world.tiles["A"]).boxes_json = json.dumps(
            [dict(id="old", xyxy=[10, 10, 50, 50], target_xy=[20, 25], deleted=False)]
        )
        db.commit()
    tile = get_tile(world, "A")
    same = world.client.put(
        f"/api/detection-tiles/{world.tiles['A']}/boxes", headers=world.headers,
        json={"base_version": tile["version"], "boxes": tile["boxes"]},
    ).json()
    assert same["boxes"][0]["target_xy"] == [20, 25]
    moved = world.client.put(
        f"/api/detection-tiles/{world.tiles['A']}/boxes", headers=world.headers,
        json={"base_version": same["version"], "boxes": [dict(same["boxes"][0], xyxy=[10, 10, 70, 50])]},
    ).json()
    assert moved["boxes"][0]["target_xy"] == [40, 30]


def test_part1_ui_accept_route_saves_the_proposal(world):
    """UI posts to /part1/runs/.../proposals/{id}, not the legacy detector-runs path."""
    tile = get_tile(world, "A")
    url = f"/api/detection-tiles/{world.tiles['A']}/part1/runs/{world.job}/proposals/1"
    res = post(world, url, decision="accept", version=tile["version"])
    assert res.status_code == 200, res.text
    (box,) = res.json()["tile"]["boxes"]
    assert box["xyxy"] == [100, 100, 140, 140]
    listed = world.client.get(
        f"/api/detection-tiles/{world.tiles['A']}/part1/runs/{world.job}/proposals?threshold=0.4",
        headers=world.headers,
    )
    assert listed.status_code == 200, listed.text
    reviewed = [row for row in listed.json() if row["id"] == 1]
    assert reviewed and reviewed[0]["reviewed"] is True


def test_part1_ui_accept_refuses_a_complete_tile(world):
    """A completed tile must say so instead of looking like Accept did nothing."""
    set_complete(world, "A")
    tile = get_tile(world, "A")
    url = f"/api/detection-tiles/{world.tiles['A']}/part1/runs/{world.job}/proposals/1"
    res = post(world, url, decision="accept", version=tile["version"])
    assert res.status_code == 409, res.text
    assert "complete" in res.json()["detail"].lower()
    assert get_tile(world, "A")["boxes"] == []


def test_accepting_one_proposal_needs_no_soma(world):
    tile = get_tile(world, "A")
    res = post(world, tile_url(world, "A", "1"), decision="accept", version=tile["version"])
    assert res.status_code == 200, res.text
    (box,) = res.json()["tile"]["boxes"]
    assert box["xyxy"] == [100, 100, 140, 140]
    assert box["target_xy"] == [120, 120]
    # A box the reviewer redrew is accepted at the new bounds, centred.
    res = post(
        world, tile_url(world, "A", "2"), decision="accept",
        version=res.json()["tile"]["version"], bounds=[190, 190, 250, 230],
    )
    assert res.status_code == 200, res.text
    redrawn = [b for b in res.json()["tile"]["boxes"] if b["xyxy"] == [190, 190, 250, 230]]
    assert redrawn and redrawn[0]["target_xy"] == [220, 210]
    assert summary(world)["tiles"][world.tiles["A"]]["pending"] == 0


def test_rejecting_one_proposal_removes_it_from_pending(world):
    tile = get_tile(world, "A")
    assert post(world, tile_url(world, "A", "1"), decision="reject", version=tile["version"]).status_code == 200
    assert summary(world)["tiles"][world.tiles["A"]]["pending"] == 1
    assert post(world, tile_url(world, "A", "commit"), threshold=0.4).json()["committed"] == 1


# --- the per-run index -----------------------------------------------------------------


def test_index_is_built_once_and_rebuilt_when_the_store_changes(world):
    from annotator_platform.services import detector_results as results

    store = world.root / "run" / "output" / "boxes.sqlite"
    assert results.prepared(world.job, store) is None
    assert summary(world)["pending"] == 4
    built = results.prepared(world.job, store)
    assert built and built.is_file()
    stamp = built.stat().st_mtime_ns
    assert summary(world)["pending"] == 4
    assert built.stat().st_mtime_ns == stamp  # reused, not rebuilt

    conn = sqlite3.connect(store)
    conn.execute("insert into raw values(9,'w',300,400,340,440,0.95)")
    conn.execute("insert into spatial values(9,300,340,400,440)")
    conn.commit()
    conn.close()
    assert results.prepared(world.job, store) is None
    assert summary(world)["pending"] == 5


def test_big_runs_report_preparing_until_the_index_is_ready(world, monkeypatch):
    import threading

    from annotator_platform.services import detector_results as results

    gate = threading.Event()
    real = results.build_index

    def slow(*args):
        gate.wait(60)  # each request below waits up to 5 s for the build
        return real(*args)

    monkeypatch.setattr(results, "build_index", slow)
    monkeypatch.setattr(results, "_BUILDS", {})
    data = world.client.get(stack_url(world, "summary"), headers=world.headers).json()
    # The request waits briefly, then reports that the index is still being built.
    assert data["ready"] is False and data["preparing"] is True and data["pending"] == 0
    assert post(world, stack_url(world, "commit"), threshold=0.4).status_code == 409
    gate.set()
    for worker in list(results._BUILDS.values()):
        worker.join(10)
    data = summary(world)
    assert data["ready"] is True and data["preparing"] is False and data["pending"] == 4


def test_failed_index_build_is_reported(world, monkeypatch):
    from annotator_platform.services import detector_results as results

    def broken(*args):
        raise OSError("disk full")

    monkeypatch.setattr(results, "build_index", broken)
    monkeypatch.setattr(results, "_BUILDS", {})
    monkeypatch.setattr(results, "_ERRORS", {})
    res = world.client.get(stack_url(world, "summary"), headers=world.headers)
    assert res.status_code == 500 and "disk full" in res.json()["detail"]


def test_duplicate_mask_matches_pairwise_iou():
    from annotator_platform.services import detector_results as results

    existing = [[0, 0, 10, 10], [100, 100, 140, 140]]
    boxes = [[1, 1, 11, 11], [20, 20, 30, 30], [102, 102, 142, 142], [0, 0, 10, 4]]
    mask = results.duplicate_mask(boxes, existing)
    expected = [any(results.iou(b, e) >= results.DUPLICATE_IOU for e in existing) for b in boxes]
    assert mask.tolist() == expected == [True, False, True, False]
    assert results.duplicate_mask(boxes, []).tolist() == [False] * 4
    assert results.duplicate_mask([], existing).tolist() == []


# --- deleting runs and detectors ---------------------------------------------------------


def delete_run(w, remove_boxes=False):
    return w.client.delete(
        f"/api/stacks/{w.stack}/detector-runs/{w.job}", params={"remove_boxes": remove_boxes}, headers=w.headers
    )


def plane_runs(w):
    return w.client.get(f"/api/stacks/{w.stack}/planes/{w.plane}/detector-runs", headers=w.headers).json()


def test_committed_boxes_carry_the_model_name(world):
    post(world, stack_url(world, "commit"), threshold=0.4)
    tile = get_tile(world, "A")
    assert {b["source_model"] for b in tile["boxes"]} == {"fake"}
    # Editing a committed box keeps where it came from.
    saved = world.client.put(
        f"/api/detection-tiles/{world.tiles['A']}/boxes", headers=world.headers,
        json={"base_version": tile["version"], "boxes": [dict(tile["boxes"][0], xyxy=[100, 100, 150, 150])]},
    ).json()
    assert saved["boxes"][0]["source_model"] == "fake"


def test_deleted_run_disappears_and_its_boxes_stay_labelled(world):
    from annotator_platform.db.models import Job
    from annotator_platform.db.simple_flow import ProposalReview
    from annotator_platform.services import detector_results as results

    post(world, tile_url(world, "A", "commit"), threshold=0.4)
    post(world, tile_url(world, "B", "discard"), threshold=0.4)
    index = results.index_path(world.job)
    assert index.is_file()
    out = delete_run(world)
    assert out.status_code == 200, out.text
    assert out.json()["removed"] == 0 and out.json()["kept"] == 2
    assert plane_runs(world) == []
    with _db() as db:
        assert db.get(Job, world.job) is None
        assert not db.scalars(select(ProposalReview).where(ProposalReview.job_id == world.job)).all()
    assert not index.exists()
    boxes = get_tile(world, "A")["boxes"]
    assert len(boxes) == 2 and {b["source_model"] for b in boxes} == {"fake"}
    assert world.client.get(stack_url(world, "summary"), headers=world.headers).status_code == 404
    assert delete_run(world).status_code == 404


def test_deleting_a_run_can_remove_its_boxes_except_on_complete_tiles(world):
    hand_box(world, "B", [300, 300, 350, 350])
    post(world, stack_url(world, "commit"), threshold=0.4)
    set_complete(world, "A")
    out = delete_run(world, remove_boxes=True).json()
    assert out["removed"] == 2 and out["kept"] == 2 and out["complete_tiles"] == 1
    assert [b["xyxy"] for b in get_tile(world, "B")["boxes"]] == [[300, 300, 350, 350]]
    assert {b["source_model"] for b in get_tile(world, "A")["boxes"]} == {"fake"}


def test_run_files_are_deleted_only_inside_this_apps_storage(world):
    from annotator_platform.config import get_settings
    from annotator_platform.db.models import Job, JobStatus, User

    # The fixture's run lives outside the app's storage, like a run copied from another deployment.
    outside = world.root / "run"
    assert delete_run(world).json()["files_removed"] is False
    assert outside.is_dir()

    workdir = get_settings().storage_root / "jobs" / "own-run"
    (workdir / "output").mkdir(parents=True)
    _write_store(workdir / "output" / "boxes.sqlite", PROPOSALS)
    cfg = dict(
        action="cellfinder_detect", model_name="fake", family="yolo11", scope="plane",
        stack_id=world.stack, plane_id=world.plane, tiles=[[world.tiles["A"], [0, 0, 600, 600]]],
    )
    with _db() as db:
        db.add(Job(id="own-run", project_id=world.project, kind="predict", status=JobStatus.completed,
                   created_by=db.scalar(select(User.id).where(User.username == "admin")),
                   config_json=json.dumps(cfg), output_path=str(workdir / "output")))
        db.commit()
    res = world.client.delete(f"/api/stacks/{world.stack}/detector-runs/own-run", headers=world.headers)
    assert res.status_code == 200, res.text
    assert res.json()["files_removed"] is True and not workdir.exists()


def test_a_run_in_progress_cannot_be_deleted(world):
    from annotator_platform.db.models import Job, JobStatus

    with _db() as db:
        db.get(Job, world.job).status = JobStatus.running
        db.commit()
    assert delete_run(world).status_code == 409
    assert len(plane_runs(world)) == 1


def test_deleted_detector_is_gone_with_its_runs(world):
    from annotator_platform.db.models import Job, ModelRegistry

    with _db() as db:
        db.add(ModelRegistry(id="det-1", project_id=world.project, name="fake", architecture="yolo11",
                             checkpoint_format="yolo11", checkpoint_path="/nowhere/fake.pt", metrics_json="{}"))
        job = db.get(Job, world.job)
        job.config_json = json.dumps({**json.loads(job.config_json), "model_id": "det-1"})
        db.commit()
    listed = world.client.get(f"/api/projects/{world.project}/box-detectors", headers=world.headers).json()
    assert "det-1" in [m["id"] for m in listed["models"]]
    post(world, tile_url(world, "A", "commit"), threshold=0.4)

    res = world.client.delete(f"/api/projects/{world.project}/box-detectors/det-1", headers=world.headers)
    assert res.status_code == 200, res.text
    assert res.json()["runs"] == 1 and res.json()["kept"] == 2
    listed = world.client.get(f"/api/projects/{world.project}/box-detectors", headers=world.headers).json()
    assert "det-1" not in [m["id"] for m in listed["models"]]
    assert plane_runs(world) == []
    started = world.client.post(
        f"/api/detection-tiles/{world.tiles['A']}/detector-runs", headers=world.headers,
        json={"model_id": "det-1", "scope": "tile"},
    )
    assert started.status_code == 422
    again = world.client.delete(f"/api/projects/{world.project}/box-detectors/det-1", headers=world.headers)
    assert again.status_code == 404


# --- permissions ---------------------------------------------------------------------


def _member(world, role):
    from annotator_platform.db.models import ProjectMember, User
    from annotator_platform.services.auth import hash_password

    with _db() as db:
        user = User(username=role.value + "1", display_name=role.value, password_hash=hash_password("long-password-1"))
        db.add(user)
        db.flush()
        db.add(ProjectMember(project_id=world.project, user_id=user.id, role=role))
        db.commit()
    res = world.client.post("/api/auth/login", json={"username": role.value + "1", "password": "long-password-1"})
    assert res.status_code == 200, res.text
    return {"Authorization": "Bearer " + res.json()["access_token"]}


def test_editor_works_at_tile_level_but_not_stack_level(world):
    from annotator_platform.db.models import Role

    editor = _member(world, Role.editor)
    version = get_tile(world, "A")["version"]
    commit = world.client.post(
        tile_url(world, "A", "commit"), headers=editor, json={"threshold": 0.4, "version": version}
    )
    assert commit.status_code == 200, commit.text
    assert commit.json()["committed"] == 2
    assert world.client.post(tile_url(world, "A", "undo-commit"), headers=editor, json={}).status_code == 200
    assert world.client.post(tile_url(world, "B", "discard"), headers=editor, json={"threshold": 0.4}).status_code == 200
    for action in ("commit", "discard", "undo-commit"):
        res = world.client.post(stack_url(world, action), headers=editor, json={"threshold": 0.4})
        assert res.status_code == 403, (action, res.text)
        assert res.json()["detail"] == "A project owner or admin is required"
    # Reading what a run has done is open to editors.
    assert world.client.get(stack_url(world, "summary"), headers=editor).status_code == 200
