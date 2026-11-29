"""Configure a private cluster pilot and exercise its real API and workers."""

import argparse
import io
import json
import math
import os
from pathlib import Path
import secrets
import time
import uuid

import httpx
from PIL import Image, ImageDraw
import yaml


def configure(args):
    release = Path(__file__).resolve().parents[2]
    args.state.mkdir(mode=0o700, exist_ok=True)
    synthetic = args.state / "synthetic"
    synthetic.mkdir(exist_ok=True)
    path = args.state / "config.yaml"
    config = {
        "app": {
            "secret_key": secrets.token_urlsafe(48),
            "frontend_dist": str(release / "platform/frontend/dist"),
            "public_base_url": "http://127.0.0.1:18780",
            "cors_origins": [],
        },
        "database": {"url": f"sqlite:///{args.state / 'annotator.db'}"},
        "storage": {"root": str(args.state / "storage"), "tile_cache_mb": 256},
        "source": {"permitted_roots": [str(args.slide.parent), str(synthetic)]},
        "auth": {"bootstrap_admin_password": secrets.token_urlsafe(20)},
        "scheduler": {
            "adapter": "slurm", "cpu_partition": "elscn.q",
            "default_partition": "gpu.q", "default_gres": "gpu:1",
            "python_env": str(release / "venv/bin/python"),
        },
        "astroseg": {"package_path": str(release / "astroseg")},
    }
    with path.open("x", encoding="utf-8") as handle:
        yaml.safe_dump(config, handle)
    print(f"Created private configuration {path}")


def call(client, method, route, body=None):
    response = client.request(method, "/api" + route, json=body)
    if not response.is_success:
        raise RuntimeError(f"{method} {route} returned {response.status_code}: {response.text[:2000]}")
    return response


def project_stack(client, name, folder, planes, **metadata):
    project = call(client, "POST", "/projects", {"name": name, "source_folder": str(folder), **metadata}).json()
    stack = call(client, "POST", f"/projects/{project['id']}/stacks", {"name": name, "planes": planes}).json()
    return project["id"], call(client, "GET", f"/stacks/{stack['id']}").json()


def real_slide(client, slide):
    import numpy as np
    import openslide

    with openslide.OpenSlide(str(slide)) as source:
        thumbnail = np.asarray(source.get_thumbnail((512, 512)))
        height, width = thumbnail.shape[:2]
        chroma = np.ptp(thumbnail, axis=2)
        chroma[: max(1, height // 20)] = 0
        y, x = np.unravel_index(chroma.argmax(), chroma.shape)
        slide_width, slide_height = source.dimensions
        left = max(0, min(slide_width - 512, int(x * slide_width / width) - 256))
        top = max(0, min(slide_height - 512, int(y * slide_height / height) - 256))
    name = "Lab SVS pilot"
    projects = call(client, "GET", "/projects").json()
    existing = next((p for p in projects if p["name"] == name and p["source_folder"] == str(slide.parent)), None)
    if existing:
        detail = call(client, "GET", f"/projects/{existing['id']}").json()
        project = existing["id"]
        stack = call(client, "GET", f"/stacks/{detail['stacks'][0]['id']}").json()
    else:
        project, stack = project_stack(client, name, slide.parent, [{"order_index": 0, "filename": slide.name}], stain="IBA1 (filename metadata)")
    plane = stack["planes"][0]
    if not stack["work_regions"]:
        call(client, "POST", f"/stacks/{stack['id']}/work-regions", {
            "name": "First SVS test region", "x": left, "y": top,
            "width": 512, "height": 512, "plane_ids": [plane["id"]],
        })
    level = math.ceil(math.log2(max(plane["width"], plane["height"])))
    started = time.monotonic()
    tile = call(client, "GET", f"/planes/{plane['id']}/pyramid/{level}/{left // 512}/{top // 512}")
    with Image.open(io.BytesIO(tile.content)) as image:
        image.load()
        tile_size = image.size
    overview = call(client, "GET", f"/planes/{plane['id']}/pyramid/8/0/0")
    with Image.open(io.BytesIO(overview.content)) as image:
        image.load()
        overview_size = image.size
    print(json.dumps({"project": project, "stack": stack["id"], "size": [plane["width"], plane["height"]], "levels": plane["levels"],
        "mpp": [stack["pixel_size_x_um"], stack["pixel_size_y_um"]], "tile": tile_size,
        "overview": overview_size, "read_ms": round((time.monotonic() - started) * 1000)}), flush=True)


def wait_job(client, project_id, job_id):
    deadline = time.monotonic() + 900
    while time.monotonic() < deadline:
        jobs = call(client, "GET", f"/projects/{project_id}/jobs").json()
        job = next(job for job in jobs if job["id"] == job_id)
        if job["status"] == "completed":
            print(f"{job['kind']} completed on Slurm job {job['scheduler_id']}", flush=True)
            return Path(job["output_path"])
        if job["status"] in {"failed", "canceled"}:
            raise RuntimeError(f"Slurm job {job['scheduler_id']} {job['status']}: {job['error_message']}")
        time.sleep(4)
    raise TimeoutError(f"Job {job_id} is still queued or running")


def synthetic_training(client, directory, resume_export=None):
    if resume_export:
        for project in call(client, "GET", "/projects").json():
            if not project["name"].startswith("Synthetic software test train "):
                continue
            target = project["id"]
            jobs = call(client, "GET", f"/projects/{target}/jobs").json()
            if not any(job["id"] == resume_export for job in jobs):
                continue
            snapshots = call(client, "GET", f"/projects/{target}/snapshots").json()
            train_from_export(client, target, snapshots[0]["id"], resume_export)
            return
        raise ValueError("Existing synthetic export job was not found")
    run = directory / uuid.uuid4().hex[:8]
    selections = []
    for split in ("train", "val"):
        folder = run / split
        folder.mkdir(parents=True)
        planes = []
        for index in range(3):
            name = f"plane-{index}.tif"
            image = Image.new("RGB", (96, 96), (25, 15, 35))
            ImageDraw.Draw(image).ellipse((27, 28, 55, 57), fill=(210, 110, 90))
            image.save(folder / name)
            planes.append({"filename": name, "order_index": index, "z_um": index})
        project, stack = project_stack(client, f"Synthetic software test {split} {run.name}", folder, planes,
            donor_id=f"synthetic-{split}", specimen_id=f"synthetic-{split}")
        if split == "train":
            target = project
        call(client, "POST", f"/stacks/{stack['id']}/ops", {
            "client_op_id": uuid.uuid4().hex, "base_revision": 0, "op_type": "draw_new",
            "payload": {"plane_id": stack["planes"][1]["id"], "grade": 5, "points": [[27, 28], [55, 28], [55, 57], [27, 57]]},
        })
        snapshot = call(client, "POST", "/snapshots", {"stack_id": stack["id"], "name": "Synthetic test annotations"}).json()
        selections.append({"snapshot_id": snapshot["id"], "split": split,
            "donor_id": f"synthetic-{split}", "specimen_id": f"synthetic-{split}",
            "pixel_size_x_um": stack["pixel_size_x_um"], "pixel_size_y_um": stack["pixel_size_y_um"],
            "z_positions_um": [0, 1, 2], "modality": "engineered", "depth_mode": "projection",
            "depth_evidence": "Synthetic fixture for software smoke testing", "calibration_confirmed": True})
    export = call(client, "POST", f"/projects/{target}/datasets/guided", {"selections": selections}).json()
    train_from_export(client, target, selections[0]["snapshot_id"], export["id"])


def train_from_export(client, target, snapshot_id, export_id):
    dataset = wait_job(client, target, export_id) / "dataset.json"
    train = call(client, "POST", f"/projects/{target}/jobs/train", {
        "snapshot_id": snapshot_id, "dataset_json": str(dataset),
        "name": "Synthetic GPU smoke test", "mode": "2.5d", "epochs": 1, "width": 8, "queries": 4, "patch_size": 32,
    }).json()
    print(f"Submitted synthetic GPU training as Slurm job {train['scheduler_id']}", flush=True)
    output = wait_job(client, target, train["id"])
    models = call(client, "GET", f"/projects/{target}/models").json()
    if not any(Path(model["checkpoint_path"]).is_file() for model in models):
        raise RuntimeError("Training did not register its checkpoint")
    print(f"Verified registered synthetic GPU checkpoint in {output}", flush=True)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["configure", "slide", "train"])
    parser.add_argument("--state", required=True, type=lambda value: Path(value).resolve())
    parser.add_argument("--slide", required=True, type=lambda value: Path(value).resolve(strict=True))
    parser.add_argument("--url", default="http://127.0.0.1:18780")
    parser.add_argument("--resume-export", help="Reuse a completed synthetic export job by app job ID")
    args = parser.parse_args()
    if args.action == "configure":
        configure(args)
        return
    config = yaml.safe_load((args.state / "config.yaml").read_text())
    with httpx.Client(base_url=args.url, trust_env=False, timeout=60) as client:
        token = call(client, "POST", "/auth/login", {"username": "admin", "password": config["auth"]["bootstrap_admin_password"]}).json()
        client.headers["Authorization"] = f"Bearer {token['access_token']}"
        if args.action == "slide":
            real_slide(client, args.slide)
        else:
            synthetic_training(client, args.state / "synthetic", args.resume_export)


if __name__ == "__main__":
    main()
