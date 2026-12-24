"""API checks for LIF instance-mask proposal workflow."""
from __future__ import annotations

import time

from test_lif_intake import lif_env  # noqa: F401


def test_lif_project_defaults_to_instance_workflow(lif_env):
    client = lif_env["client"]
    headers = lif_env["headers"]
    created = client.post(
        "/api/projects/lif",
        headers=headers,
        json={"name": "LIF instances", "lif_path": str(lif_env["lif"])},
    )
    assert created.status_code == 200, created.text
    project = client.get(f"/api/projects/{created.json()['id']}", headers=headers).json()
    assert project["workflow"] == "instance_masks"
    assert project["stacks"]
    catalog = client.get("/api/instance/catalog", headers=headers)
    assert catalog.status_code == 200
    assert {item["id"] for item in catalog.json()["methods"]} >= {"dapi_seeded_zlink"}


def test_two_model_project_cannot_start_instance_run(lif_env):
    client = lif_env["client"]
    headers = lif_env["headers"]
    created = client.post(
        "/api/projects",
        headers=headers,
        json={"name": "SVS default", "source_folder": str(lif_env["svs"])},
    )
    assert created.status_code == 200, created.text
    project = client.get(f"/api/projects/{created.json()['id']}", headers=headers).json()
    assert project["workflow"] == "two_model"


def test_instance_run_writes_proposal_overlay(lif_env):
    client = lif_env["client"]
    headers = lif_env["headers"]
    created = client.post(
        "/api/projects/lif",
        headers=headers,
        json={"name": "LIF run", "lif_path": str(lif_env["lif"])},
    )
    assert created.status_code == 200, created.text
    project = client.get(f"/api/projects/{created.json()['id']}", headers=headers).json()
    stack_id = project["stacks"][0]["id"]
    started = client.post(
        f"/api/projects/{project['id']}/stacks/{stack_id}/instance-run",
        headers=headers,
        json={
            "method": "dapi_seeded_zlink",
            "allow_real_tissue": True,
            "depth_reviewer": "synthetic fixture",
            "depth_evidence": "known geometry",
        },
    )
    assert started.status_code == 200, started.text
    payload = None
    for _ in range(40):
        payload = client.get(
            f"/api/projects/{project['id']}/stacks/{stack_id}/instance-run",
            headers=headers,
        ).json()
        if payload["status"]["status"] in {"complete", "failed"}:
            break
        time.sleep(0.25)
    assert payload is not None
    assert payload["status"]["status"] == "complete", payload
    assert payload["accepted"] is False
    overlay = client.get(
        f"/api/projects/{project['id']}/stacks/{stack_id}/instance-overlay?plane_index=0",
        headers=headers,
    )
    assert overlay.status_code == 200
    assert overlay.headers["content-type"].startswith("image/png")
    plain = client.get(
        f"/api/projects/{project['id']}/stacks/{stack_id}/instance-overlay?plane_index=0&proposals=false",
        headers=headers,
    )
    assert plain.status_code == 200
    assert plain.content != overlay.content
