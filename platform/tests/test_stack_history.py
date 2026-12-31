from test_stage2_annotate import _setup_stack, _square


def test_ten_actions_across_save(client, auth_header, fixture_dir):
    _, stack, plane, _ = _setup_stack(client, auth_header, fixture_dir)
    base = f"/api/stacks/{stack}"
    revision = 0
    saved = None
    for edit in range(11):
        response = client.post(base + "/ops", headers=auth_header, json={
            "client_op_id": f"draw-{edit}", "base_revision": revision, "op_type": "draw_new",
            "payload": {"plane_id": plane, "points": _square(edit * 42, 20)},
        })
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["status"] == "applied", result
        revision = result["result_revision"]
        if edit == 5:
            saved = client.post(base + "/versions", headers=auth_header, json={"operation_id": "save"})
            assert saved.status_code == 200, saved.text
    repeated = client.post(base + "/versions", headers=auth_header, json={"operation_id": "save"})
    assert repeated.json() == saved.json()
    for direction in ("undo", "redo"):
        for _ in range(10):
            response = client.post(base + "/versions/" + direction, headers=auth_header)
            assert response.status_code == 200, response.text
        assert client.post(base + "/versions/" + direction, headers=auth_header).status_code == 409
    version = client.get(base + f"/versions/{saved.json()['id']}", headers=auth_header).json()
    assert version["counts"]["cells"] == 6
    assert version["counts"]["cell_plane_masks"] == 6
    mask = client.get(base + f"/versions/{saved.json()['id']}/masks/{version['masks'][0]['id']}",
                      headers=auth_header)
    assert mask.content.startswith(b"\x93NUMPY")


def test_save_rotation_and_restore(client, auth_header, fixture_dir):
    _, stack, _, _ = _setup_stack(client, auth_header, fixture_dir)
    base = f"/api/stacks/{stack}/versions"
    versions = []
    for i in range(7):
        saved = client.post(base, headers=auth_header, json={"operation_id": f"save-{i}"})
        assert saved.status_code == 200, saved.text
        versions.append(saved.json()["id"])
    value = client.get(base, headers=auth_header).json()
    assert [v["id"] for v in value["versions"]] == list(reversed(versions[1:]))
    old = base + "/" + str(versions[1])
    view = client.get(old, headers=auth_header).json()
    bad = client.post(old + "/restore", headers=auth_header, json={"working_token": "stale", "working": "discard"})
    assert bad.status_code == 409
    restored = client.post(old + "/restore", headers=auth_header, json={
        "working_token": view["working_token"], "working": "discard",
    })
    assert restored.status_code == 200, restored.text
    value = client.get(base, headers=auth_header).json()
    assert [v["id"] for v in value["versions"] if v["active"]] == [versions[1]]
    assert not value["undo"]



def test_editor_cannot_undo_a_collaborators_change(client, auth_header, fixture_dir):
    from annotator_platform.db import session
    from annotator_platform.db.models import ProjectMember, Role, User
    from annotator_platform.services.auth import create_token, hash_password

    project, stack, plane, _ = _setup_stack(client, auth_header, fixture_dir)
    with session.SessionLocal() as db:
        colleague = User(username="other-editor", display_name="Other", password_hash=hash_password("test"))
        db.add(colleague)
        db.flush()
        db.add(ProjectMember(project_id=project, user_id=colleague.id, role=Role.editor))
        db.commit()
        other = {"Authorization": "Bearer " + create_token(colleague)}
    base = f"/api/stacks/{stack}"
    drawn = client.post(base + "/ops", headers=auth_header, json={
        "client_op_id": "draw", "base_revision": 0, "op_type": "draw_new",
        "payload": {"plane_id": plane, "points": _square(20, 20)},
    }).json()
    grade = client.post(base + "/ops", headers=other, json={
        "client_op_id": "grade", "base_revision": drawn["result_revision"], "op_type": "grade",
        "payload": {"cell_id": drawn["result"]["cell_id"], "grade": 5},
    })
    assert grade.status_code == 200, grade.text
    conflict = client.post(base + "/versions/undo", headers=auth_header)
    assert conflict.status_code == 409, conflict.text
    assert client.post(base + "/versions/undo", headers=other).status_code == 200
    assert client.post(base + "/versions/undo", headers=auth_header).status_code == 200
