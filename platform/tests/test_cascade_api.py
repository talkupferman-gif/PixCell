import json
import uuid
from pathlib import Path


def setup(client, headers, fixture_dir):
    p = client.post(
        "/api/projects",
        headers=headers,
        json=dict(name="Cascade", source_folder=str(fixture_dir)),
    ).json()
    s = client.post(
        f"/api/projects/{p['id']}/stacks",
        headers=headers,
        json=dict(
            name="Three planes",
            planes=[
                dict(order_index=i, filename=f"plane_{v}.tif")
                for i, v in enumerate("abc")
            ],
        ),
    ).json()
    d = client.get(f"/api/stacks/{s['id']}", headers=headers).json()
    return p["id"], s["id"], d["planes"]


def put(client, headers, sid, key, kind, payload, version=0, request=None):
    return client.put(
        f"/api/stacks/{sid}/cascade/items/{key}",
        headers=headers,
        json=dict(
            kind=kind,
            payload=payload,
            base_version=version,
            request_id=request or str(uuid.uuid4()),
        ),
    )


def test_conditional_state_and_malformed_inputs(client, auth_header, fixture_dir):
    _, sid, planes = setup(client, auth_header, fixture_dir)
    url = f"/api/stacks/{sid}/cascade"
    first = client.get(url, headers=auth_header)
    tag = first.headers["etag"]
    conditional = {**auth_header, "If-None-Match": tag}
    unchanged = client.get(url, headers=conditional)
    assert unchanged.status_code == 304 and not unchanged.content
    for payload in (
        {"pixel_size_um": "wrong"},
        {"z_um": 4},
        {"order_confirmed": "false"},
        {"split": []},
        {"depth_mode": []},
        {"donor_id": 4},
    ):
        assert (
            put(client, auth_header, sid, "settings", "settings", payload).status_code
            == 422
        )
    base = dict(plane_id=planes[1]["id"], xyxy=[50, 50, 200, 200], target_xy=[100, 100])
    for changes in (
        {"xyxy": None},
        {"target_xy": [True, 100]},
        {"plane_id": []},
        {"cell_id": []},
    ):
        assert (
            put(client, auth_header, sid, "bad", "box", {**base, **changes}).status_code
            == 422
        )
    saved = put(client, auth_header, sid, "target", "box", base).json()
    changed = client.get(url, headers=conditional)
    assert changed.status_code == 200 and changed.headers["etag"] != tag
    tag = changed.headers["etag"]
    cell = saved["payload"]["cell_id"]
    grade = client.post(
        f"/api/stacks/{sid}/ops",
        headers=auth_header,
        json=dict(
            client_op_id="grade",
            base_revision=0,
            op_type="grade",
            payload=dict(cell_id=cell, grade=5),
        ),
    )
    assert grade.status_code == 200
    assert (
        client.get(url, headers={**auth_header, "If-None-Match": tag}).status_code
        == 200
    )
    assert client.get(url, headers={"If-None-Match": tag}).status_code in (401, 403)


def test_viewport_mask_lookup_uses_one_query(client, auth_header, fixture_dir):
    from annotator_platform.db import session
    from annotator_platform.db.models import Cell, CellPlaneMask
    from annotator_platform.services.annotations import list_cells_in_viewport
    from sqlalchemy import event

    _, sid, planes = setup(client, auth_header, fixture_dir)
    with session.SessionLocal() as db:
        for i in range(4):
            cell = Cell(stack_id=sid, stable_id=f"cell-{i}", grade=5)
            db.add(cell)
            db.flush()
            db.add(
                CellPlaneMask(
                    cell_id=cell.id,
                    plane_id=planes[0]["id"],
                    x=i * 100,
                    y=0,
                    width=20,
                    height=20,
                    mask_path="synthetic-only",
                    revision=7,
                )
            )
        db.commit()
        statements = []

        def record(conn, cursor, statement, parameters, context, executemany):
            statements.append(statement)

        event.listen(db.bind, "before_cursor_execute", record)
        try:
            rows = list_cells_in_viewport(db, sid, planes[0]["id"], 50, 0, 100, 100)
        finally:
            event.remove(db.bind, "before_cursor_execute", record)
        assert len(statements) == 1
        assert [row["stable_id"] for row in rows] == ["cell-1"]
        assert rows[0]["mask"]["revision"] == 7


def test_box_identity_conflicts_and_frozen_masks(client, auth_header, fixture_dir):
    pid, sid, planes = setup(client, auth_header, fixture_dir)
    settings = dict(
        donor_id="real-donor-a",
        split="train",
        order_confirmed=True,
        alignment_reviewed=True,
        pixel_size_um=None,
        z_um=None,
        depth_mode="unverified",
    )
    assert (
        put(client, auth_header, sid, "settings", "settings", settings).status_code
        == 200
    )
    payload = dict(
        plane_id=planes[1]["id"], xyxy=[50, 50, 200, 220], target_xy=[100, 120]
    )
    a = put(client, auth_header, sid, "target", "box", payload, request="create")
    assert a.status_code == 200, a.text
    cell = a.json()["payload"]["cell_id"]
    assert put(
        client, auth_header, sid, "target", "box", payload, request="create"
    ).json()["replayed"]
    b = put(
        client,
        auth_header,
        sid,
        "target",
        "box",
        {**payload, "cell_id": cell},
        version=0,
    )
    assert b.status_code == 409
    assert (
        put(
            client,
            auth_header,
            sid,
            "other-plane",
            "box",
            {**payload, "plane_id": planes[0]["id"], "cell_id": cell},
        ).status_code
        == 200
    )
    assert (
        put(
            client,
            auth_header,
            sid,
            "complete",
            "coverage",
            dict(
                plane_id=planes[1]["id"],
                xyxy=[0, 0, 400, 400],
                coverage_kind="detector_complete",
            ),
        ).status_code
        == 200
    )
    # Box creation does not invent a soma or a segmentation mask.
    assert (
        client.get(
            f"/api/stacks/{sid}/annotations?plane_id={planes[1]['id']}",
            headers=auth_header,
        ).json()["cells"]
        == []
    )
    op = client.post(
        f"/api/stacks/{sid}/ops",
        headers=auth_header,
        json=dict(
            client_op_id="mask",
            base_revision=0,
            op_type="add_to_cell",
            payload=dict(
                cell_id=cell,
                plane_id=planes[1]["id"],
                points=[[90, 100], [140, 100], [140, 160], [90, 160]],
            ),
        ),
    )
    assert op.status_code == 200, op.text
    review = dict(cell_id=cell, plane_id=planes[1]["id"], complete=True, absent=False)
    assert (
        put(
            client,
            auth_header,
            sid,
            f"review:{cell}:{planes[1]['id']}",
            "review",
            review,
        ).status_code
        == 200
    )
    snapshot = client.post(
        f"/api/projects/{pid}/cascade/datasets",
        headers=auth_header,
        json=dict(stack_ids=[sid]),
    )
    assert snapshot.status_code == 200, snapshot.text
    root = Path(snapshot.json()["path"]).parent / "s0"
    stack = json.loads((root / "stack.json").read_text())
    labels = json.loads((root / "annotations.json").read_text())
    assert stack["pixel_size_um"] is None and all(
        p["z_um"] is None for p in stack["planes"]
    )
    assert len(labels["cells"]) == 1 and labels["cells"][0]["planes"][0]["complete"]
    assert labels["coverage"][0]["kind"] == "detector_complete"
    assert labels["cells"][0]["grade"] == 0
    client.post(
        f"/api/stacks/{sid}/ops",
        headers=auth_header,
        json=dict(
            client_op_id="more-mask",
            base_revision=op.json()["result_revision"],
            op_type="add_to_cell",
            payload=dict(
                cell_id=cell,
                plane_id=planes[1]["id"],
                points=[[140, 110], [150, 110], [150, 120], [140, 120]],
            ),
        ),
    )
    second = client.post(
        f"/api/projects/{pid}/cascade/datasets",
        headers=auth_header,
        json=dict(stack_ids=[sid]),
    ).json()
    updated = json.loads(
        (Path(second["path"]).parent / "s0" / "annotations.json").read_text()
    )
    assert not updated["cells"][0]["planes"][0]["complete"]
    assert json.loads((root / "annotations.json").read_text()) == labels


def test_cascade_rejects_invalid_inputs_and_cross_stack_cells(
    client, auth_header, fixture_dir
):
    p, a, pa = setup(client, auth_header, fixture_dir)
    _, b, pb = setup(client, auth_header, fixture_dir)
    x = put(
        client,
        auth_header,
        a,
        "a",
        "box",
        dict(plane_id=pa[0]["id"], xyxy=[10, 10, 30, 30], target_xy=[20, 20]),
    ).json()
    bad = put(
        client,
        auth_header,
        b,
        "b",
        "box",
        dict(
            plane_id=pb[0]["id"],
            xyxy=[10, 10, 30, 30],
            target_xy=[20, 20],
            cell_id=x["payload"]["cell_id"],
        ),
    )
    assert bad.status_code == 422
    assert (
        put(
            client,
            auth_header,
            a,
            "bad",
            "box",
            dict(plane_id=pa[0]["id"], xyxy=[10, 10, 30, 30], target_xy=[100, 100]),
        ).status_code
        == 422
    )
    for sid, split in [(a, "train"), (b, "val")]:
        assert (
            put(
                client,
                auth_header,
                sid,
                "settings",
                "settings",
                dict(donor_id="same", split=split, order_confirmed=True),
            ).status_code
            == 200
        )
    assert (
        client.post(
            f"/api/projects/{p}/cascade/datasets",
            headers=auth_header,
            json=dict(stack_ids=[a, b]),
        ).status_code
        == 422
    )
    assert (
        client.post(
            f"/api/projects/{p}/cascade/jobs",
            headers=auth_header,
            json=dict(action="train_detector", dataset_id="../../secret"),
        ).status_code
        == 422
    )
    assert client.get(f"/api/stacks/{a}/cascade").status_code in {401, 403}


def test_prediction_acceptance_is_explicit_reversible_and_target_scoped(
    client, auth_header, fixture_dir
):
    import sqlite3

    import numpy as np
    from annotator_platform.config import get_settings
    from annotator_platform.db.models import AnnotationOp, Job, JobStatus, User
    from annotator_platform.db.session import SessionLocal
    from sqlalchemy import select

    pid, sid, planes = setup(client, auth_header, fixture_dir)
    root = get_settings().storage_root / "j" / "p"
    root.mkdir(parents=True)
    out = root / "output"
    out.mkdir()
    (out / "fragments").mkdir()
    manifest = root / "stack.json"
    manifest.write_text(
        json.dumps(dict(planes=[dict(plane_id=p["id"]) for p in planes]))
    )
    prob = np.zeros((3, 32, 32), np.float32)
    prob[:, 8:16, 8:16] = 1
    fp = out / "fragments" / "frag.npz"
    np.savez(
        fp,
        probability=prob,
        valid=np.ones_like(prob, bool),
        plane_indices=np.array([0, 1, 2]),
    )
    fp.with_suffix(".json").write_text(
        json.dumps(
            dict(
                id="frag",
                source_xyxy=[90, 90, 140, 140],
                target_xy=[110, 110],
                origin_xy=[100, 100],
                size=32,
                plane_indices=[0, 1, 2],
                center_plane=1,
            )
        )
    )
    with sqlite3.connect(out / "work.sqlite") as store:
        store.execute("CREATE TABLE fragments(id,box_id,path,x0,y0,size,center)")
        store.execute(
            "INSERT INTO fragments VALUES (?,?,?,?,?,?,?)",
            ("frag", "box", str(fp), 100, 100, 32, 1),
        )
        store.execute("CREATE TABLE identities(id,parent)")
        store.execute("INSERT INTO identities VALUES ('box','box')")
    (out / "reconstruction.json").write_text("{}")
    (root / "result.json").write_text(
        json.dumps(
            dict(
                kind="cascade_predict",
                action="segment",
                path=str(out / "reconstruction.json"),
                stack_id=sid,
            )
        )
    )
    with SessionLocal() as db:
        user = db.scalar(select(User))
        job = Job(
            project_id=pid,
            kind="cascade_predict",
            status=JobStatus.completed,
            config_json=json.dumps(dict(stack_id=sid, manifest=str(manifest))),
            created_by=user.id,
            output_path=str(out),
        )
        db.add(job)
        db.commit()
        jid = job.id
    route = f"/api/stacks/{sid}/cascade/jobs/{jid}/fragments/frag"
    preview = client.get(route + f"/planes/{planes[0]['id']}", headers=auth_header)
    assert preview.status_code == 200
    assert (
        client.get(f"/api/stacks/{sid}/cascade", headers=auth_header).json()["cells"]
        == []
    )
    body = dict(grade=5, expected_revision=0, request_id="accept-fragment")
    accepted = client.post(route + "/accept", headers=auth_header, json=body)
    assert accepted.status_code == 200, accepted.text
    assert client.post(route + "/accept", headers=auth_header, json=body).json()[
        "replayed"
    ]
    state = client.get(f"/api/stacks/{sid}/cascade", headers=auth_header).json()
    assert len(state["cells"]) == 1 and state["cells"][0]["grade"] == 5
    assert len([i for i in state["items"] if i["kind"] == "box"]) == 1
    for p in planes:
        a = client.get(
            f"/api/stacks/{sid}/annotations?plane_id={p['id']}", headers=auth_header
        ).json()
        assert a["cells"][0]["id"] == accepted.json()["cell_id"]
    with SessionLocal() as db:
        op = db.scalar(
            select(AnnotationOp).where(AnnotationOp.client_op_id == "accept-fragment")
        ).id
    undo = client.post(
        f"/api/stacks/{sid}/ops/{op}/inverse",
        headers=auth_header,
        json=dict(client_op_id="undo-accept"),
    )
    assert undo.status_code == 200, undo.text
    assert (
        client.get(f"/api/stacks/{sid}/cascade", headers=auth_header).json()["cells"]
        == []
    )


def test_same_cell_link_preserves_box_ownership_and_undo(
    client, auth_header, fixture_dir
):
    _, sid, planes = setup(client, auth_header, fixture_dir)
    cells = []
    for i in range(2):
        r = put(
            client,
            auth_header,
            sid,
            f"b{i}",
            "box",
            dict(
                plane_id=planes[i]["id"], xyxy=[50, 50, 200, 200], target_xy=[100, 100]
            ),
        )
        cells.append(r.json()["payload"]["cell_id"])
    linked = client.post(
        f"/api/stacks/{sid}/ops",
        headers=auth_header,
        json=dict(
            client_op_id="link",
            base_revision=0,
            op_type="link",
            payload=dict(
                target_cell_id=cells[0], source_cell_ids=[cells[1]], grade_choice=0
            ),
        ),
    )
    assert linked.status_code == 200, linked.text
    state = client.get(f"/api/stacks/{sid}/cascade", headers=auth_header).json()
    assert all(i["payload"]["cell_id"] == cells[0] for i in state["items"])
    undo = client.post(
        f"/api/stacks/{sid}/ops/{linked.json()['op_id']}/inverse",
        headers=auth_header,
        json=dict(client_op_id="undo-link"),
    )
    assert undo.status_code == 200, undo.text
    state = client.get(f"/api/stacks/{sid}/cascade", headers=auth_header).json()
    assert {
        i["payload"]["cell_id"]
        for i in state["items"]
        if not i["payload"].get("deleted")
    } == set(cells)
