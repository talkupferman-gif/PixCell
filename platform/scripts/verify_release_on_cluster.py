"""Smoke-test a complete PixCell release in an isolated Slurm staging runtime."""
import argparse
from pathlib import Path
import json
import os
import sqlite3
import subprocess


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("release", type=Path)
    parser.add_argument("state", type=Path)
    args = parser.parse_args()
    if not os.environ.get("SLURM_JOB_ID"):
        raise SystemExit("Run verification in a Slurm compute allocation.")
    project, release, state = (p.resolve(strict=True) for p in (args.project, args.release, args.state))
    if not state.is_relative_to(project / "runtimes/staging"):
        raise SystemExit("State must be in the staging runtime.")
    if state.joinpath("annotator.db").exists():
        raise SystemExit("Use a fresh staging runtime directory.")
    from preview_runtime import snapshot
    snapshot(project, state, release)
    os.environ["ANNOTATOR_CONFIG"] = str(state / "config.yaml")
    os.environ["PIXCELL_RELEASE_ROOT"] = str(release)
    from fastapi.testclient import TestClient
    from annotator_platform.app import app
    from annotator_platform.config import get_settings
    from annotator_platform.services.ssh_login import issue
    settings = get_settings()
    address = next(iter(settings.app.allowed_clients), "127.0.0.1")
    with TestClient(app, client=(address, 50000)) as client:
        response = client.get("/api/health")
        assert response.status_code == 200, response.text
        health = response.json()
        assert health["release"] == release.name, health
        assert client.get("/").status_code == 200
        with sqlite3.connect(state / "annotator.db") as db:
            user, = db.execute("SELECT id FROM users WHERE username=?",
                               (settings.auth.bootstrap_admin_user,)).fetchone()
            quick_check, = db.execute("PRAGMA quick_check").fetchone()
            assert quick_check == "ok"
        grant = issue(user)
        login = client.post("/api/auth/ssh-login", json={"code": grant})
        assert login.status_code == 200, login.text
        headers = {"Authorization": "Bearer " + login.json()["access_token"]}
        projects = client.get("/api/projects", headers=headers)
        assert projects.status_code == 200, projects.text
        with sqlite3.connect(state / "annotator.db") as db:
            stack, = db.execute("SELECT id FROM source_stacks ORDER BY id LIMIT 1").fetchone()
        versions = f"/api/stacks/{stack}/versions"
        r = client.get(versions, headers=headers)
        assert r.status_code == 200, r.text
        assert r.json()["versions"], r.text
        save = client.post(versions, headers=headers, json={"operation_id": "slurm-smoke"})
        assert save.status_code == 200, save.text
    bubblewrap = subprocess.run(["bwrap", "--ro-bind", "/", "/", "true"],
                               capture_output=True, text=True)
    print(json.dumps({"release": release.name, "staging": str(state), "health": health,
                      "preview_namespace": bubblewrap.returncode == 0,
                      "preview_namespace_error": bubblewrap.stderr.strip()}))


if __name__ == "__main__":
    main()
