"""Exercise editor saves on a private pilot copy and leave fixtures for browser QA."""
import json
from pathlib import Path
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select
from annotator_platform.app import app
from annotator_platform.config import get_settings
from annotator_platform.db import session
from annotator_platform.db.simple_flow import CellSet, DetectionTile
from annotator_platform.db.models import SourceStack

settings = get_settings()
qa = settings.storage_root.parent
assert qa.name.startswith("editor-qa-")
project = settings.auth.self_service_project_id
with TestClient(app) as client:
    token = client.post("/api/auth/signup",json={"username":"editor-qa","password":"temporary-editor-test"}).json()["access_token"]
    client.headers["Authorization"] = "Bearer " + token
    with session.SessionLocal() as db:
        tile = db.scalar(select(DetectionTile).join(SourceStack).where(
            SourceStack.project_id == project))
        assert tile
        tile.width, tile.height = 256, 128  # non-square edge fixture on the real plane
        tile.complete = False
        tile.boxes_json = json.dumps([dict(id="fixture", xyxy=[tile.x+10,tile.y+10,tile.x+30,tile.y+40],
            target_xy=[tile.x+17,tile.y+22],deleted=False,source_run="test-run",proposal_id=0)])
        tile_id, stack_id = tile.id, tile.stack_id
        directory = qa/"synthetic"
        directory.mkdir()
        planes = {"000":"center.png", "001":"neighbor.png"}
        for file in planes.values(): Image.new("L",(128,128),64).save(directory/file)
        for label, complete in [("Cell 10",False),("Cell 2",False),("Cell 1",True)]:
            cell = CellSet(project_id=project, path=str(directory), source="import", crop_size=128,
                plane_count=2, label=label, complete=complete, meta_json=json.dumps(dict(planes=planes)))
            db.add(cell)
            db.flush()
            if label=="Cell 2": cell_id=cell.id
        db.commit()
    base = "/api/detection-tiles/" + tile_id
    original = client.get(base).json()
    assert Path(original["image_path"]).is_file()
    def put(boxes, version):
        return client.put(base+"/boxes",json=dict(boxes=boxes, base_version=version))
    deleted = put([],original["version"]).json()
    assert deleted["boxes"] == []
    assert put(original["boxes"],original["version"]).status_code == 409
    assert put(original["boxes"],deleted["version"]).json()["boxes"] == original["boxes"]
    base = "/api/cell-sets/"+cell_id
    def edit(mode,plane="000",**kwargs):
        return client.post(base+"/mask",json=dict(mode=mode,plane_key=plane,**kwargs))
    first = [[10,10],[30,10],[30,30],[10,30]]
    second = [[70,70],[90,70],[90,90],[70,90]]
    assert edit("draw",points=first,base_revision="empty").is_success
    assert edit("draw",points=second).is_success
    assert edit("draw",plane="001",points=first).is_success
    before = client.get(base+"/mask/000")
    neighbor = client.get(base+"/mask/001").content
    assert edit("clear",base_revision="empty").status_code == 409
    removed = edit("clear",base_revision=before.headers["X-Mask-Revision"]).json()
    assert client.get(base+"/mask/000").status_code == 404
    assert client.get(base+"/mask/001").content == neighbor
    assert edit("restore",snapshot=removed["previous"],base_revision="empty").is_success
    assert client.get(base+"/mask/000").content == before.content
    assert client.post(base+"/complete").is_success
    assert edit("clear").status_code == 409
    assert client.post(base+"/reopen").is_success
    guest = client.post("/api/auth/guest").json()["access_token"]
    client.headers["Authorization"] = "Bearer "+guest
    assert edit("clear").status_code == 403
    assert client.get(base+"/mask/000").is_success
    (qa/"fixtures.json").write_text(json.dumps(dict(project=project,stack=stack_id,tile=tile_id,cell=cell_id)))
print("PASS: mask revisions, disconnected deletion, exact restore, neighbor isolation, guest and completion locks, detector provenance and tile location",flush=True)
