"""Hard-delete project API."""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import select


def _db():
    from annotator_platform.db import session

    return session.SessionLocal()


def test_owner_can_hard_delete_project(client, auth_header, fixture_dir):
    created = client.post(
        "/api/projects",
        headers=auth_header,
        json={"name": "Delete Me", "source_folder": str(fixture_dir)},
    )
    assert created.status_code == 200, created.text
    project_id = created.json()["id"]

    detail = client.get(f"/api/projects/{project_id}", headers=auth_header)
    assert detail.status_code == 200
    assert detail.json()["can_delete_project"] is True

    wrong = client.request(
        "DELETE",
        f"/api/projects/{project_id}",
        headers=auth_header,
        json={"confirm_name": "Wrong Name"},
    )
    assert wrong.status_code == 422, wrong.text

    deleted = client.request(
        "DELETE",
        f"/api/projects/{project_id}",
        headers=auth_header,
        json={"confirm_name": "Delete Me"},
    )
    assert deleted.status_code == 200, deleted.text
    body = deleted.json()
    assert body["deleted"] is True
    assert body["project_id"] == project_id
    assert body.get("backup") and Path(body["backup"]).is_file()

    listed = client.get("/api/projects", headers=auth_header)
    assert listed.status_code == 200
    assert project_id not in {row["id"] for row in listed.json()}

    from annotator_platform.db.models import Project, ProjectMember

    with _db() as db:
        assert db.get(Project, project_id) is None
        members = db.scalars(
            select(ProjectMember).where(ProjectMember.project_id == project_id)
        ).all()
        assert members == []


def test_non_owner_cannot_hard_delete(client, auth_header, fixture_dir):
    from annotator_platform.db.models import ProjectMember, Role, User
    from annotator_platform.services.auth import hash_password

    created = client.post(
        "/api/projects",
        headers=auth_header,
        json={"name": "Keep Me", "source_folder": str(fixture_dir)},
    )
    assert created.status_code == 200, created.text
    project_id = created.json()["id"]

    with _db() as db:
        editor = User(
            username="editor-del",
            display_name="editor-del",
            password_hash=hash_password("editor-del-password"),
        )
        db.add(editor)
        db.flush()
        db.add(ProjectMember(project_id=project_id, user_id=editor.id, role=Role.editor))
        db.commit()

    login = client.post(
        "/api/auth/login",
        json={"username": "editor-del", "password": "editor-del-password"},
    )
    assert login.status_code == 200, login.text
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    denied = client.request(
        "DELETE",
        f"/api/projects/{project_id}",
        headers=headers,
        json={"confirm_name": "Keep Me"},
    )
    assert denied.status_code == 403, denied.text
    assert client.get(f"/api/projects/{project_id}", headers=auth_header).status_code == 200
