"""Integration checks run on a private pilot copy."""
import json, os
from pathlib import Path
from PIL import Image
from fastapi.testclient import TestClient
from sqlalchemy import select
from annotator_platform.config import get_settings
from annotator_platform.db import session
from annotator_platform.db.models import SourceStack,ProjectMember,User,Role,Job,JobStatus
from annotator_platform.db.simple_flow import DetectionTile,CellSet
from annotator_platform.services.auth import create_token
from annotator_platform.app import create_app

qa=Path(os.environ["QA"])
assert qa.name.startswith("nav-qa-") and get_settings().storage_root==qa/"storage"
get_settings().app.allowed_clients.append("testclient")
client=TestClient(create_app())
session.init_db()
with session.SessionLocal() as db:
    owner=db.scalar(select(User).where(User.username==get_settings().auth.bootstrap_admin_user))
    client.headers["Authorization"]="Bearer "+create_token(owner)
    tile=db.scalar(select(DetectionTile).where(DetectionTile.boxes_json!="[]"))
    if tile is None:tile=db.scalar(select(DetectionTile))
    stack=db.get(SourceStack,tile.stack_id)
    project=stack.project_id
    root="/api/projects/"+project
    management=root+"/stack-management"
    target=dict(target_id=stack.id)
    prior=client.get("/api/detection-tiles/"+tile.id).json()
    assert client.get(root).json()["can_manage_stacks"]
    editor=User(username="nav-editor-check",password_hash="unused")
    db.add(editor);db.flush()
    db.add(ProjectMember(project_id=project,user_id=editor.id,role=Role.editor));db.commit()
    auth={"Authorization":"Bearer "+create_token(editor)}
    assert client.post(management+"/trash",json=target,headers=auth).status_code==403
    active=Job(project_id=project,kind="predict",status=JobStatus.queued,created_by=owner.id,config_json=json.dumps(dict(stack_id=stack.id)))
    db.add(active);db.commit()
    assert client.post(management+"/trash",json=target).status_code==409
    active.status=JobStatus.completed;db.commit()
    fixture=qa/"nav-fixture"
    fixture.mkdir()
    Image.new("RGB",(256,256),"gray").save(fixture/"plane.png")
    for label,source in (("Navigation test cell","export"),("Independent import","import")):
        db.add(CellSet(project_id=project,path=str(fixture),label=label,source=source,
            source_tile_id=tile.id if source=="export" else None,source_stack_id=stack.id if source=="export" else None,
            meta_json=json.dumps(dict(planes={"000":"plane.png"}))))
    db.commit()
    cells=client.get(root+"/cell-sets").json()
    assert client.post(management+"/trash",json=target).is_success
    assert stack.id not in [s["id"] for s in client.get(root).json()["stacks"]]
    assert client.get("/api/stacks/"+stack.id).status_code==410
    assert client.get("/api/detection-tiles/"+tile.id).status_code==410
    assert client.post("/api/detection-tiles/"+tile.id+"/detector-runs",json={}).status_code==410
    assert client.post(root+"/jobs/train-detector",json=dict(tile_ids=[tile.id])).status_code==410
    assert all(c["source_stack_id"]!=stack.id for c in client.get(root+"/cell-sets").json())
    assert any(c["label"]=="Independent import" for c in client.get(root+"/cell-sets").json())
    linked=next(c for c in cells if c["label"]=="Navigation test cell")
    assert client.get("/api/cell-sets/"+linked["id"]).status_code==410
    assert client.post(management+"/restore",json=target).is_success
    assert client.get("/api/detection-tiles/"+tile.id).json()==prior
    assert client.get(root+"/cell-sets").json()==cells
    (qa/"nav-test.json").write_text(json.dumps(dict(project=project,stack=stack.id,tile=tile.id)))
print("Stack trash permissions, active jobs, access guards and annotation restoration passed",flush=True)
