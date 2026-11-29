"""Run an isolated browser-test server; never reads lab files or an existing DB.

Usage: PYTHONPATH=backend:../astroseg/src python scripts/e2e_server.py --info frontend/.e2e/fixture.json
The temporary root is deliberately fresh on every run. Ctrl-C stops the server.
"""

import argparse
import json
import os
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw
import yaml


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=18080)
    parser.add_argument("--info", type=Path, required=True)
    args = parser.parse_args()
    # Workers change their working directory. Preserve import roots when this
    # harness is run from source without installing either editable package.
    if os.environ.get("PYTHONPATH"):
        os.environ["PYTHONPATH"] = os.pathsep.join(
            str(Path(p).resolve())
            for p in os.environ["PYTHONPATH"].split(os.pathsep)
            if p
        )
    root = Path(tempfile.mkdtemp(prefix="astroseg-browser-test-"))
    images = root / "images"
    images.mkdir()
    for i in range(3):
        image = Image.new("RGB", (512, 512), (80 + i * 15, 55, 90))
        draw = ImageDraw.Draw(image)
        draw.ellipse((100, 110, 160, 170), fill=(230, 190, 80))
        draw.line(
            [(140, 140), (220 + i * 10, 170), (280, 120)], fill=(210, 170, 70), width=3
        )
        image.save(images / f"plane_{i}.tif")
    package = Path(__file__).resolve().parents[2] / "astroseg"
    config = {
        "app": {
            "secret_key": os.urandom(32).hex(),
            "cors_origins": ["http://127.0.0.1:15173"],
        },
        "database": {"url": f"sqlite:///{root / 'test.db'}"},
        "storage": {"root": str(root / "storage")},
        "source": {"permitted_roots": [str(images)]},
        "auth": {"bootstrap_admin_password": "browser-test-only"},
        "scheduler": {"adapter": "local"},
        "astroseg": {"package_path": str(package)},
    }
    path = root / "config.yaml"
    path.write_text(yaml.safe_dump(config))
    os.environ["ANNOTATOR_CONFIG"] = str(path)
    os.environ["ANNOTATOR_TEST"] = "1"
    from fastapi.testclient import TestClient
    from annotator_platform.app import create_app
    from annotator_platform.db import session
    from annotator_platform.db.models import ProjectMember, Role

    app = create_app()

    def checked(response):
        response.raise_for_status()
        return response.json()

    with TestClient(app) as client:
        token = checked(
            client.post(
                "/api/auth/login",
                json={"username": "admin", "password": "browser-test-only"},
            )
        )["access_token"]
        headers = {"Authorization": "Bearer " + token}
        reviewer = checked(
            client.post(
                "/api/auth/users",
                headers=headers,
                json={"username": "reviewer", "password": "browser-test-only"},
            )
        )
        projects = []
        for index in range(2):
            project = checked(
                client.post(
                    "/api/projects",
                    headers=headers,
                    json={
                        "name": f"Browser donor {index}",
                        "source_folder": str(images),
                        "donor_id": f"fixture-donor-{index}",
                        "specimen_id": f"fixture-specimen-{index}",
                    },
                )
            )
            with session.SessionLocal() as db:
                db.add(
                    ProjectMember(
                        project_id=project["id"],
                        user_id=reviewer["id"],
                        role=Role.editor,
                    )
                )
                db.commit()
            stack = checked(
                client.post(
                    f"/api/projects/{project['id']}/stacks",
                    headers=headers,
                    json={
                        "name": "Pilot stack",
                        "planes": [
                            {
                                "order_index": i,
                                "filename": f"plane_{i}.tif",
                                "z_um": float(i),
                            }
                            for i in range(3)
                        ],
                    },
                )
            )
            detail = checked(client.get(f"/api/stacks/{stack['id']}", headers=headers))
            checked(
                client.post(
                    f"/api/stacks/{stack['id']}/ops",
                    headers=headers,
                    json={
                        "client_op_id": "seed",
                        "base_revision": 0,
                        "op_type": "draw_new",
                        "payload": {
                            "plane_id": detail["planes"][0]["id"],
                            "points": [[100, 110], [160, 110], [160, 170], [100, 170]],
                            "grade": 5,
                        },
                    },
                )
            )
            checked(
                client.post(
                    "/api/snapshots",
                    headers=headers,
                    json={"stack_id": stack["id"], "name": "Reviewed pilot"},
                )
            )
            projects.append({"id": project["id"], "stack_id": stack["id"]})
    args.info.parent.mkdir(parents=True, exist_ok=True)
    args.info.write_text(
        json.dumps(
            {
                "api": f"http://127.0.0.1:{args.port}",
                "projects": projects,
                "root": str(root),
            },
            indent=2,
        )
    )
    print(f"Isolated fixture: {root}", flush=True)
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=args.port, access_log=False)


if __name__ == "__main__":
    main()
