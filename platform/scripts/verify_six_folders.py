"""Exercise the normal API on the migrated staging catalog; writes are staging-only."""
import json
import os
from pathlib import Path
import sqlite3
import sys
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import event
from annotator_platform.app import app
from annotator_platform.config import get_settings
from annotator_platform.db import session
from annotator_platform.services.ssh_login import issue


def run():
    cfg = get_settings()
    data = cfg.storage_root
    assert data.is_relative_to(Path.cwd().resolve() / "development/staging")
    assert cfg.database.url == "sqlite:///" + str(data / "annotator.db")
    with sqlite3.connect(data / "annotator.db") as db, TestClient(app, client=(
            next(iter(cfg.app.allowed_clients), "127.0.0.1"), 50000)) as client:
        user, = db.execute("SELECT id FROM users WHERE username=?", (cfg.auth.bootstrap_admin_user,)).fetchone()
        response = client.post("/api/auth/ssh-login", json={"code": issue(user)})
        response.raise_for_status()
        client.headers["Authorization"] = "Bearer " + response.json()["access_token"]
        def get(path):
            result = client.get(path)
            result.raise_for_status()
            return result
        assert get("/").content and get("/api/health").json()
        pid, stack, tile, cell, raw = db.execute("SELECT project_id,source_stack_id,source_tile_id,id,meta_json FROM cell_sets LIMIT 1").fetchone()
        plane, size, overlap = db.execute("SELECT plane_id,tile_size,overlap FROM detection_tiles WHERE id=?", (tile,)).fetchone()
        get("/api/projects")
        get(f"/api/projects/{pid}")
        opened = []
        statements = []
        def observe(name, args):
            if name == "open" and isinstance(args[0], str):
                opened.append(args[0])
        sys.addaudithook(observe)
        event.listen(session._engine, "before_cursor_execute", lambda conn,cursor,sql,*args: statements.append(sql))
        grid = get(f"/api/stacks/{stack}/planes/{plane}/detection-tiles?summary=true&tile_size={size}&overlap={overlap}").json()
        assert grid["tiles"] and all("boxes" not in row for row in grid["tiles"])
        assert not any("boxes_json" in sql.lower() for sql in statements)
        assert not any(str(data / "working") in path for path in opened)
        get(f"/api/detection-tiles/{tile}")
        assert get(f"/api/detection-tiles/{tile}/image").content
        get(f"/api/cell-sets/{cell}")
        assert get(f"/api/cell-sets/{cell}/image/000").content
        versions = f"/api/stacks/{stack}/versions"
        checkpoint = client.post(versions, json={"operation_id": str(uuid4())})
        checkpoint.raise_for_status()
        checkpoint_id = checkpoint.json()["id"]
        body = {"plane_key":"000","mode":"draw","points":[[2,2],[8,8]],"brush":4}
        if db.execute("SELECT complete FROM cell_sets WHERE id=?", (cell,)).fetchone()[0]:
            client.post(f"/api/cell-sets/{cell}/reopen").raise_for_status()
        saved = client.post(f"/api/cell-sets/{cell}/mask", json=body)
        saved.raise_for_status()
        assert get(f"/api/cell-sets/{cell}/mask/000").content
        inspected = get(f"{versions}/{checkpoint_id}").json()
        client.post(f"{versions}/{checkpoint_id}/restore",
                    json={"working_token":inspected["working_token"],"working":"discard"}).raise_for_status()
        checked = False
        for job, raw in db.execute("SELECT id,config_json FROM jobs WHERE kind='predict'"):
            spec = json.loads(raw)
            matching = db.execute("SELECT id FROM detection_tiles WHERE plane_id=? LIMIT 1",(spec.get("plane_id"),)).fetchone()
            if matching and spec.get("action") == "cellfinder_detect":
                get(f"/api/detection-tiles/{matching[0]}/detector-runs/{job}?threshold=0.05")
                checked = True
                break
        if not checked:
            raise ValueError("No real detector overlay was verified")
        print("Passed project, grid SQL/file scope, tile pixels, cell edit/reopen, saved stack restore and detector overlay")


if __name__ == "__main__":
    run()

