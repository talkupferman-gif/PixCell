from fastapi.testclient import TestClient
from sqlalchemy import select
from annotator_platform.app import app
from annotator_platform.config import get_settings
from annotator_platform.db import session
from annotator_platform.db.models import ProjectMember, Role, User

settings=get_settings()
assert settings.storage_root.parent.name.startswith("access-qa-")
project=settings.auth.self_service_project_id
with TestClient(app) as client:
    assert client.get("/api/auth/access").json()=={"self_service":True}
    response=client.post("/api/auth/guest")
    assert response.status_code==200,response.text
    client.headers["Authorization"]="Bearer "+response.json()["access_token"]
    projects=client.get("/api/projects")
    assert projects.status_code==200,projects.text
    assert [p["id"] for p in projects.json()]==[project]
    stack=client.get("/api/projects/"+project).json()["stacks"][0]["id"]
    plane=client.get("/api/stacks/"+stack).json()["planes"][0]["id"]
    tiles=client.get(f"/api/stacks/{stack}/planes/{plane}/detection-tiles")
    assert tiles.status_code==200,tiles.text
    tile=tiles.json()["tiles"][0]["id"]
    assert client.get("/api/detection-tiles/"+tile).is_success
    assert client.put("/api/detection-tiles/"+tile+"/boxes",json={}).status_code==403
    assert client.get("/api/projects/"+project+"/jobs").status_code==403
    assert client.post("/api/auth/signup",json=dict(username="astroseg-guest",password="integration-password")).status_code==409
    assert client.post("/api/auth/signup",json=dict(username="stage-editor",password="short")).status_code==422
    body=dict(username="Stage-Editor",password="integration-password")
    signup=client.post("/api/auth/signup",json=body)
    assert signup.status_code==201,signup.text
    assert client.post("/api/auth/signup",json=body).status_code==409
    assert client.post("/api/auth/login",json=body).is_success
    client.headers["Authorization"]="Bearer "+signup.json()["access_token"]
    assert [p["id"] for p in client.get("/api/projects").json()]==[project]
    assert client.post(f"/api/projects/{project}/stack-management/trash",json={"target_id":stack}).status_code==403
    with session.SessionLocal() as db:
        user=db.scalar(select(User).where(User.username=="stage-editor"))
        roles=db.scalars(select(ProjectMember.role).where(ProjectMember.user_id==user.id)).all()
        assert roles==[Role.editor]
print("Guest scope, write guards, sign-up, duplicate names, sign-in and editor permissions passed",flush=True)
