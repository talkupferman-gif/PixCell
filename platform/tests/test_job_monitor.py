from __future__ import annotations

import json
from pathlib import Path

from annotator_platform.scheduler.base import parse_sacct_details, parse_squeue_details
from annotator_platform.services.job_monitor import parse_log_progress, read_progress, useful_log_lines
from annotator_platform.db.models import Job, JobStatus


def test_parse_squeue_details_reads_cluster_columns():
    row = parse_squeue_details("894859|gpu.q|annotator-0b2f536d|segev.munitz|RUNNING|1:16|4:00:00|1|elscn-126")
    assert row["job_num"] == "894859"
    assert row["partition"] == "gpu.q"
    assert row["name"] == "annotator-0b2f536d"
    assert row["user"] == "segev.munitz"
    assert row["state"] == "RUNNING"
    assert row["time"] == "1:16"
    assert row["nodes"] == "1"
    assert row["node"] == "elscn-126"


def test_parse_sacct_details_prefers_parent_job_row():
    text = "\n".join(
        [
            "894859.batch|gpu.q|batch|segev.munitz|COMPLETED|1:20|4:00:00|1|elscn-126",
            "894859|gpu.q|annotator-0b2f536d|segev.munitz|COMPLETED|1:20|4:00:00|1|elscn-126",
        ]
    )
    row = parse_sacct_details(text, "894859")
    assert row["name"] == "annotator-0b2f536d"
    assert row["node"] == "elscn-126"
    assert row["state"] == "COMPLETED"


def test_parse_log_progress_reads_epoch_line():
    parsed = parse_log_progress(["epoch=2 windows=898 last_loss=0.022758"], epochs=5)
    assert parsed["epoch"] == 2
    assert parsed["windows_done"] == 898
    assert parsed["last_loss"] == 0.022758
    assert parsed["fraction"] == 0.4


def test_read_progress_prefers_progress_json(tmp_path: Path):
    workdir = tmp_path / "run"
    workdir.mkdir()
    (workdir / "progress.json").write_text(
        json.dumps(
            {
                "phase": "epoch 2/5",
                "epoch": 2,
                "epochs": 5,
                "done": 420,
                "total": 898,
                "fraction": 0.37,
                "last_loss": 0.02,
            }
        ),
        encoding="utf-8",
    )
    job = Job(id="j1", project_id="p1", kind="train", status=JobStatus.running, created_by="u1")
    job.progress = 0.0
    detail = read_progress(job, {"epochs": 5}, workdir, [])
    assert detail["phase"] == "epoch 2/5"
    assert detail["windows_done"] == 420
    assert detail["windows_total"] == 898
    assert detail["fraction"] == 0.37


def test_job_status_endpoint_returns_cluster_and_progress(client, auth_header, fixture_dir):
    project = client.post(
        "/api/projects",
        headers=auth_header,
        json={"name": "jobs", "source_folder": str(fixture_dir)},
    ).json()
    from annotator_platform.db import session
    from annotator_platform.db.models import Job, JobStatus, User
    from sqlalchemy import select

    with session.SessionLocal() as db:
        admin = db.scalar(select(User).where(User.username == "admin"))
        job = Job(
            project_id=project["id"],
            kind="train",
            status=JobStatus.queued,
            created_by=admin.id,
            scheduler_id="local:demo",
            config_json='{"epochs": 5}',
        )
        db.add(job)
        db.commit()
        job_id = job.id

    listed = client.get(f"/api/projects/{project['id']}/jobs", headers=auth_header)
    assert listed.status_code == 200, listed.text
    row = next(item for item in listed.json() if item["id"] == job_id)
    assert "cluster" in row
    assert row["cluster"]["job_num"] == "local:demo"
    assert "progress_detail" in row

    detail = client.get(f"/api/jobs/{job_id}", headers=auth_header)
    assert detail.status_code == 200, detail.text
    payload = detail.json()
    assert payload["id"] == job_id
    assert payload["cluster"]["job_num"]
    assert "progress_detail" in payload
    assert "log_lines" in payload


def test_useful_log_lines_keep_epoch_and_loss(tmp_path: Path):
    log = tmp_path / "job.log"
    log.write_text("loading weights\nepoch=1 windows=898 last_loss=0.02\n", encoding="utf-8")
    job = Job(id="j1", project_id="p1", kind="train", status=JobStatus.running, created_by="u1")
    job.log_path = str(log)
    lines = useful_log_lines(job, tmp_path)
    assert any("epoch=1" in line for line in lines)
