"""Promote the tested development platform or restore a compatible platform snapshot."""
import argparse
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time


def copy_platform(source, target):
    shutil.copytree(source, target, ignore=shutil.ignore_patterns(
        "node_modules", "__pycache__", ".git", ".pytest_cache", "*.tsbuildinfo"))
    if not (target / "frontend/dist/index.html").is_file():
        raise ValueError("Build the production frontend before promotion")


def _env_without_slurm():
    """Drop SLURM_* so a nested srun targets the pilot job, not this promote step."""
    return {key: value for key, value in os.environ.items() if not key.startswith("SLURM_")}


def pilot_health_ok(job, port, release_name):
    """Probe /api/health inside the pilot allocation (works from another compute job).

    The pilot binds 127.0.0.1 by default, so the check must run on the pilot node via
    ``srun --jobid``. Clear SLURM_* first — otherwise an outer sbatch allocation makes
    that srun hang. Never run this long promote loop on LoginServer.
    """
    check = subprocess.run(
        [
            "srun", f"--jobid={job}", "--overlap", "-n1", "--quiet",
            "curl", "-fsS", "--max-time", "3",
            f"http://127.0.0.1:{port}/api/health",
        ],
        capture_output=True,
        text=True,
        env=_env_without_slurm(),
    )
    if check.returncode != 0:
        return False
    try:
        payload = json.loads(check.stdout)
    except json.JSONDecodeError:
        return False
    return payload.get("release") == release_name


def run(root, action, label):
    root = root.resolve()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", label):
        raise ValueError("Use a simple release label")
    main = root / "main"
    if (root / "current").resolve() != main:
        raise ValueError("Complete the initial six-folder migration first")
    state = root / "data/runtime"
    versions = root / "versions"
    name = datetime.now().strftime("%Y-%m-%d_") + label
    archive = versions / name
    source = (root / "development" if action == "promote" else versions / label) / "platform"
    if action == "promote" and archive.exists():
        raise ValueError(f"Snapshot exists: {name}")
    if action == "rollback" and (not source.parent.is_dir() or
            {p.name for p in source.parent.iterdir()} != {"release.json", "platform"}):
        raise ValueError("Snapshot manifest is missing")
    with (state / "service.lock").open("a") as lock, tempfile.TemporaryDirectory(dir=main) as tmp:
        fcntl.flock(lock, fcntl.LOCK_EX)
        pending = Path(tmp) / "platform"
        copy_platform(source, pending)
        ids = {(state / f).read_text().strip() for f in ("service.job", "service.next") if (state / f).is_file()}
        with sqlite3.connect((root / "data/annotator.db").as_uri()+"?mode=ro", uri=True) as db:
            ids.update(str(row[0]) for row in db.execute("SELECT scheduler_id FROM jobs WHERE scheduler_id IS NOT NULL"))
        active = set(subprocess.check_output(["squeue", "-h", "-o", "%i"], text=True).split())
        if active & ids or any(time.time() - f.stat().st_mtime < 1800 for f in (state / "clients").glob("*")):
            raise RuntimeError("Wait for the pilot, clients and workers to finish")
        old = Path(tmp) / "previous"
        live = main / "platform"
        live.rename(old)
        job = None
        try:
            pending.rename(live)
            job = subprocess.check_output([
                "sbatch", "--parsable", "-p", "elscn.q", "-c", "2", "--mem=4G", "-t", "08:00:00",
                "-J", "astroseg-pilot", "-o", str(state / "service-%j.log"),
                str(live / "scripts/serve_pilot.sh"), str(main), str(state)], text=True).strip().split(";")[0]
            (state / "service.job").write_text(job + "\n")
            port = (state / "port").read_text().strip() if (state / "port").exists() else "18780"
            for _ in range(180):
                status = subprocess.check_output(["squeue", "-h", "-j", job, "-o", "%T"], text=True).strip()
                if not status:
                    raise RuntimeError("Pilot exited before readiness")
                if status == "RUNNING" and pilot_health_ok(job, port, main.name):
                    break
                time.sleep(5)
            else:
                raise RuntimeError("Pilot readiness timed out")
        except BaseException:
            if job:
                subprocess.run(["scancel", job], check=True)
                while job in subprocess.check_output(["squeue", "-h", "-o", "%i"], text=True).split():
                    time.sleep(2)
            if live.exists():
                live.rename(Path(tmp) / "failed")
            old.rename(live)
            raise
        if action == "promote":
            staged = Path(tmp) / "snapshot"
            copy_platform(live, staged / "platform")
            manifest = dict(release=name, created=datetime.now(timezone.utc).isoformat(), notes=label,
                            frontend_sha256=hashlib.sha256((live / "frontend/dist/index.html").read_bytes()).hexdigest())
            tree = hashlib.sha256()
            for path in sorted((staged / "platform").rglob("*")):
                if path.is_file():
                    tree.update(str(path.relative_to(staged)).encode() + b"\0" + hashlib.sha256(path.read_bytes()).digest())
            manifest["platform_sha256"] = tree.hexdigest()
            (staged / "release.json").write_text(json.dumps(manifest, indent=2))
            staged.rename(archive)
            snapshots = sorted((p for p in versions.iterdir() if p.is_dir() and
                                {f.name for f in p.iterdir()} == {"platform", "release.json"}),
                               key=lambda p: p.stat().st_mtime_ns)
            for p in snapshots[:-4]:
                dest = root / "_trash/versions"
                dest.mkdir(parents=True, exist_ok=True)
                p.rename(dest / p.name)
        print(f"Serving {source.parent.name} as main in Slurm job {job}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["promote", "rollback"])
    parser.add_argument("label")
    parser.add_argument("--root", type=Path, default=Path.cwd())
    args = parser.parse_args()
    os.umask(0o007)
    run(args.root, args.action, args.label)

