import json

import numpy as np
import pytest
from PIL import Image
from sqlalchemy import select


def _db():
    from annotator_platform.db import session

    return session.SessionLocal()


def _setup_project(client, auth_header, fixture_dir, name="hardening"):
    project = client.post(
        "/api/projects",
        headers=auth_header,
        json={"name": name, "source_folder": str(fixture_dir)},
    )
    assert project.status_code == 200, project.text
    project = project.json()
    stack = client.post(
        f"/api/projects/{project['id']}/stacks",
        headers=auth_header,
        json={
            "name": "S",
            "planes": [{"order_index": 0, "filename": "plane_a.tif", "z_um": 0}],
        },
    )
    assert stack.status_code == 200, stack.text
    detail = client.get(f"/api/stacks/{stack.json()['id']}", headers=auth_header).json()
    return project, detail


def _add_user(username, password, project_id=None, role=None):
    from annotator_platform.db.models import ProjectMember, User
    from annotator_platform.services.auth import hash_password

    with _db() as db:
        user = User(username=username, display_name=username, password_hash=hash_password(password))
        db.add(user)
        db.flush()
        if project_id:
            db.add(ProjectMember(project_id=project_id, user_id=user.id, role=role))
        db.commit()
        return user.id


def _login(client, username, password):
    res = client.post("/api/auth/login", json={"username": username, "password": password})
    assert res.status_code == 200, res.text
    return {"Authorization": "Bearer " + res.json()["access_token"]}


def _add_job(project_id, user_id, status):
    from annotator_platform.db.models import Job

    with _db() as db:
        job = Job(project_id=project_id, kind="train", status=status, created_by=user_id)
        db.add(job)
        db.commit()
        return job.id


def _add_tile(stack_id, plane_id):
    from annotator_platform.db.simple_flow import DetectionTile

    with _db() as db:
        tile = DetectionTile(
            stack_id=stack_id, plane_id=plane_id, col=0, row=0, x=0, y=0,
            width=512, height=512, tile_size=512, overlap=64,
        )
        db.add(tile)
        db.commit()
        return tile.id


def _admin_id():
    from annotator_platform.db.models import User

    with _db() as db:
        return db.scalar(select(User.id).where(User.username == "admin"))


def test_restricted_route_lists_match_real_routes(client):
    from annotator_platform.api.routes import GLOBAL_ADMIN_ROUTES, MANAGER_ROUTES

    real = {
        (method.upper(), path.removeprefix("/api"))
        for path, operations in client.app.openapi()["paths"].items()
        for method in operations
    }
    assert not (GLOBAL_ADMIN_ROUTES | MANAGER_ROUTES) - real


def test_suggestion_overlay_is_not_treated_as_cell_set(client, auth_header, fixture_dir, tmp_path):
    import zarr

    from annotator_platform.db.models import ModelRegistry, SuggestionSet

    project, stack = _setup_project(client, auth_header, fixture_dir)
    root = zarr.open_group(str(tmp_path / "suggestions.zarr"), "w")
    group = root.create_group("cells").create_group("0")
    group.attrs["cell_id"] = "model-cell-7"
    group.attrs["bbox_zyx"] = [0, 0, 0]
    group.create_dataset("mask", data=np.ones((1, 4, 4), dtype=bool))
    with _db() as db:
        model = ModelRegistry(project_id=project["id"], name="m", checkpoint_path="m.pt")
        db.add(model)
        db.flush()
        suggestion = SuggestionSet(stack_id=stack["id"], model_id=model.id, path=str(tmp_path / "suggestions.zarr"))
        db.add(suggestion)
        db.commit()
        suggestion_id = suggestion.id
    url = (
        f"/api/stacks/{stack['id']}/suggestions/{suggestion_id}"
        f"/cells/model-cell-7/planes/{stack['planes'][0]['id']}"
    )
    res = client.get(url, headers=auth_header)
    assert res.status_code == 200, res.text
    assert res.headers["content-type"].startswith("application/x-npy")

    _add_user("outsider", "outsider-password")
    assert client.get(url, headers=_login(client, "outsider", "outsider-password")).status_code == 403


def test_editor_cannot_use_manager_or_global_routes(client, auth_header, fixture_dir):
    from annotator_platform.api.routes import MANAGER_ROUTES
    from annotator_platform.db.models import JobStatus, Role

    project, stack = _setup_project(client, auth_header, fixture_dir)
    editor_id = _add_user("editor1", "editor-password-1", project["id"], Role.editor)
    editor = _login(client, "editor1", "editor-password-1")
    job_id = _add_job(project["id"], editor_id, JobStatus.running)
    tile_id = _add_tile(stack["id"], stack["planes"][0]["id"])
    from annotator_platform.db import session
    from annotator_platform.db.models import ModelRegistry

    with session.SessionLocal() as db:
        db.add(ModelRegistry(id="detector-1", project_id=project["id"], name="d", architecture="yolo11",
                             checkpoint_format="yolo11", checkpoint_path="/nowhere/d.pt"))
        db.commit()
    params = {
        "project_id": project["id"], "job_id": job_id, "tile_id": tile_id, "stack_id": stack["id"],
        "model_id": "detector-1", "train_id": "train-1", "run_id": "run-1",
    }

    for method, path in sorted(MANAGER_ROUTES):
        res = client.request(method, "/api" + path.format(**params), headers=editor, json={})
        assert res.status_code == 403, (method, path, res.text)
        assert res.json()["detail"] == "A project owner or admin is required"

    for method, path, kwargs in [
        ("POST", "/api/projects", {"json": {"name": "x", "source_folder": str(fixture_dir)}}),
        ("POST", "/api/files/browse", {"json": {"path": str(fixture_dir)}}),
        ("GET", "/api/files/preview", {"params": {"path": str(fixture_dir / "plane_a.tif")}}),
        ("POST", "/api/auth/users", {"json": {"username": "x", "password": "long-enough-password"}}),
        ("GET", "/api/lif/import-roots", {}),
        ("POST", "/api/lif/browse", {"json": {"path": str(fixture_dir)}}),
        ("POST", "/api/projects/lif", {"json": {"name": "x", "lif_path": str(fixture_dir / "plane_a.tif")}}),
    ]:
        res = client.request(method, path, headers=editor, **kwargs)
        assert res.status_code == 403, (method, path, res.text)

    # Editors still annotate.
    boxes = client.put(
        f"/api/detection-tiles/{tile_id}/boxes",
        headers=editor,
        json={"base_version": 1, "boxes": [{"xyxy": [10, 10, 60, 60]}]},
    )
    assert boxes.status_code == 200, boxes.text
    assert client.get(f"/api/stacks/{stack['id']}", headers=editor).status_code == 200


def test_owner_and_project_admin_can_manage(client, auth_header, fixture_dir):
    from annotator_platform.db.models import Role

    project, _ = _setup_project(client, auth_header, fixture_dir)
    body = {"detector_tile_size": 2048, "detector_overlap": 256}
    url = f"/api/projects/{project['id']}/detector-settings"
    assert client.patch(url, headers=auth_header, json=body).status_code == 200

    _add_user("manager1", "manager-password-1", project["id"], Role.admin)
    manager = _login(client, "manager1", "manager-password-1")
    assert client.patch(url, headers=manager, json=body).status_code == 200
    # A project admin is not a site admin.
    res = client.post("/api/projects", headers=manager, json={"name": "y", "source_folder": "x"})
    assert res.status_code == 403


def test_site_admins_administer_every_project(client, auth_header, fixture_dir):
    from annotator_platform.config import get_settings
    from annotator_platform.db.models import ProjectMember, Role, User

    get_settings().auth.site_admins = ["site-boss"]
    first, _ = _setup_project(client, auth_header, fixture_dir, name="first")
    created = client.post(
        "/api/auth/users",
        headers=auth_header,
        json={"username": "site-boss", "password": "site-boss-password"},
    )
    assert created.status_code == 200, created.text
    boss = _login(client, "site-boss", "site-boss-password")

    second = client.post(
        "/api/projects", headers=boss, json={"name": "second", "source_folder": str(fixture_dir)}
    )
    assert second.status_code == 200, second.text
    with _db() as db:
        boss_id = db.scalar(select(User.id).where(User.username == "site-boss"))
        roles = dict(
            db.execute(
                select(ProjectMember.project_id, ProjectMember.role).where(ProjectMember.user_id == boss_id)
            ).all()
        )
        admin_roles = dict(
            db.execute(
                select(ProjectMember.project_id, ProjectMember.role).where(ProjectMember.user_id == _admin_id())
            ).all()
        )
    assert roles == {first["id"]: Role.admin, second.json()["id"]: Role.owner}
    # The bootstrap admin is always a site admin and joins projects others create.
    assert admin_roles == {first["id"]: Role.owner, second.json()["id"]: Role.admin}
    res = client.patch(
        f"/api/projects/{first['id']}/detector-settings",
        headers=boss,
        json={"detector_tile_size": 2048, "detector_overlap": 256},
    )
    assert res.status_code == 200, res.text


def test_site_admin_editor_membership_is_promoted(client, auth_header, fixture_dir):
    from annotator_platform.config import get_settings
    from annotator_platform.db.models import ProjectMember, Role
    from annotator_platform.db.session import sync_site_admins

    project, _ = _setup_project(client, auth_header, fixture_dir)
    user_id = _add_user("promoted", "promoted-password", project["id"], Role.editor)
    get_settings().auth.site_admins = ["promoted"]
    with _db() as db:
        sync_site_admins(db)
        role = db.scalar(select(ProjectMember.role).where(ProjectMember.user_id == user_id))
    assert role == Role.admin


def test_short_passwords_rejected_for_new_users(client, auth_header):
    res = client.post("/api/auth/users", headers=auth_header, json={"username": "shorty", "password": "short"})
    assert res.status_code == 422


def test_insecure_defaults_are_refused(tmp_path, monkeypatch):
    from annotator_platform import config as cfgmod
    from annotator_platform.db import session

    monkeypatch.delenv(session.ALLOW_INSECURE_ENV, raising=False)

    def settings(**kwargs):
        return cfgmod.Settings(
            storage=cfgmod.StorageCfg(root=str(tmp_path / "storage")),
            database=cfgmod.DatabaseCfg(url=f"sqlite:///{tmp_path / 'insecure.db'}"),
            **kwargs,
        )

    try:
        cfgmod.set_settings_override(settings())
        with pytest.raises(RuntimeError, match="secret_key"):
            session.init_db(reset=True)
        cfgmod.set_settings_override(settings(app=cfgmod.AppCfg(secret_key="a-real-secret-for-this-test")))
        with pytest.raises(RuntimeError, match="bootstrap_admin_password"):
            session.init_db(reset=True)
        assert session.SessionLocal is None
        with pytest.raises(RuntimeError, match="bootstrap_admin_password"):
            next(session.get_db())
        monkeypatch.setenv(session.ALLOW_INSECURE_ENV, "1")
        cfgmod.set_settings_override(settings())
        session.init_db(reset=True)
        assert session.SessionLocal is not None
    finally:
        cfgmod.set_settings_override(None)


def test_finished_jobs_cannot_be_canceled(client, auth_header, fixture_dir):
    from annotator_platform.db.models import Job, JobStatus

    project, _ = _setup_project(client, auth_header, fixture_dir)
    done = _add_job(project["id"], _admin_id(), JobStatus.completed)
    res = client.post(f"/api/jobs/{done}/cancel", headers=auth_header)
    assert res.status_code == 409, res.text
    waiting = _add_job(project["id"], _admin_id(), JobStatus.waiting)
    res = client.post(f"/api/jobs/{waiting}/cancel", headers=auth_header)
    assert res.status_code == 200, res.text
    with _db() as db:
        assert db.get(Job, done).status == JobStatus.completed
        assert db.get(Job, waiting).status == JobStatus.canceled


def _detector_stack(db, project_id, fixture_dir, donor=None):
    from annotator_platform.db.cascade import CascadeItem
    from annotator_platform.db.models import SourceStack, StackPlane
    from annotator_platform.db.simple_flow import DetectionTile

    stack = SourceStack(project_id=project_id, name="s")
    db.add(stack)
    db.flush()
    plane = StackPlane(
        stack_id=stack.id, order_index=0, filename="plane_a.tif",
        absolute_path=str(fixture_dir / "plane_a.tif"), width=512, height=512, levels=1,
    )
    db.add(plane)
    db.flush()
    db.add(DetectionTile(
        stack_id=stack.id, plane_id=plane.id, col=0, row=0, x=0, y=0, width=512, height=512,
        tile_size=512, overlap=64, complete=True,
        boxes_json=json.dumps([{"id": "b" + stack.id[:6], "xyxy": [10, 10, 50, 50]}]),
    ))
    if donor is not None:
        db.add(CascadeItem(stack_id=stack.id, key="settings", kind="settings", payload=json.dumps({"donor_id": donor})))
    db.flush()
    return stack.id


def _splits(path):
    data = json.loads(path.read_text())
    by_donor = {}
    for entry in data["stacks"]:
        by_donor.setdefault(entry["donor_id"], set()).add(entry["split"])
    assert all(len(s) == 1 for s in by_donor.values()), by_donor
    return data["split_basis"], {d: s.pop() for d, s in by_donor.items()}


def test_detector_dataset_splits_by_donor(client, auth_header, fixture_dir):
    from annotator_platform.db.simple_flow import DetectionTile
    from annotator_platform.services.simple_datasets import build_detector_dataset

    project, _ = _setup_project(client, auth_header, fixture_dir)
    with _db() as db:
        stacks = [
            _detector_stack(db, project["id"], fixture_dir, "D1"),
            _detector_stack(db, project["id"], fixture_dir, "D1"),
            _detector_stack(db, project["id"], fixture_dir, "D2"),
        ]
        db.commit()
        tiles = {
            s: db.scalar(select(DetectionTile.id).where(DetectionTile.stack_id == s)) for s in stacks
        }
        basis, splits = _splits(build_detector_dataset(db, project["id"], list(tiles.values()), val_fraction=0.5))
        assert basis == "donor"
        assert splits == {"D1": "val", "D2": "train"}

        basis, splits = _splits(build_detector_dataset(db, project["id"], [tiles[stacks[0]], tiles[stacks[1]]], val_fraction=0.2))
        assert basis == "slide"
        assert sorted(splits.values()) == ["train", "val"]

        basis, _ = _splits(build_detector_dataset(db, project["id"], [tiles[stacks[0]]], val_fraction=0.2))
        assert basis == "none"


def _cell(db, project_id, folder, stack_id):
    from annotator_platform.db.simple_flow import CellSet

    folder.mkdir(parents=True)
    (folder / "mask").mkdir()
    Image.new("RGB", (8, 8), (100, 80, 60)).save(folder / "000.png")
    np.save(folder / "mask" / "000.npy", np.ones((8, 8), np.uint8))
    (folder / "meta.json").write_text(json.dumps({"planes": {"000": "000.png"}, "crop_size": 8}))
    cell = CellSet(
        project_id=project_id, path=str(folder), source_stack_id=stack_id,
        complete=True, plane_count=1, crop_size=8,
    )
    db.add(cell)
    db.flush()
    return cell.id


def test_segmenter_dataset_keeps_slides_together(client, auth_header, fixture_dir, tmp_path):
    from annotator_platform.services.simple_datasets import build_segmenter_dataset

    project, _ = _setup_project(client, auth_header, fixture_dir)
    with _db() as db:
        a = _detector_stack(db, project["id"], fixture_dir)
        b = _detector_stack(db, project["id"], fixture_dir)
        cells = [_cell(db, project["id"], tmp_path / f"c{i}", stack) for i, stack in enumerate([a, a, b, b])]
        db.commit()

        path, _ = build_segmenter_dataset(db, project["id"], cells, val_fraction=0.2)
        basis, splits = _splits(path)
        assert basis == "slide"
        assert splits == {f"stack-{min(a, b)[:8]}": "val", f"stack-{max(a, b)[:8]}": "train"}

        # One slide only: fall back to per-cell validation and say so.
        path, _ = build_segmenter_dataset(db, project["id"], cells[:2], val_fraction=0.2)
        basis, splits = _splits(path)
        assert basis == "cell"
        assert sorted(splits.values()) == ["train", "val"]
