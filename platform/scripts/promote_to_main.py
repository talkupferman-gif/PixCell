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
import subprocess
import sys
import tempfile


def copy_platform(source, target):
    shutil.copytree(source, target, ignore=shutil.ignore_patterns(
        "node_modules", "__pycache__", ".git", ".pytest_cache", "*.tsbuildinfo"))
    if not (target / "frontend/dist/index.html").is_file():
        raise ValueError("Build the production frontend before promotion")


def fast_layout_check(root):
    """Seconds-only six-folder + dist check used before routine promote."""
    root = root.resolve()
    missing = [name for name in ("development", "main", "versions", "data", "models", "train")
               if not (root / name).is_dir()]
    if missing:
        raise ValueError(f"Missing six-folder roots: {', '.join(missing)}")
    current = root / "current"
    if not current.exists() or current.resolve() != (root / "main").resolve():
        raise ValueError("current must point at main")
    dist = root / "development/platform/frontend/dist/index.html"
    if not dist.is_file():
        raise ValueError("Build development/platform/frontend/dist before promote")


def write_version_snapshot(root, live, archive, name, label):
    """Copy live platform into versions/<name>/ and prune to the last four snapshots."""
    root = root.resolve()
    versions = root / "versions"
    versions.mkdir(parents=True, exist_ok=True)
    if archive.exists():
        raise ValueError(f"Snapshot exists: {name}")
    with tempfile.TemporaryDirectory(dir=versions) as snap_tmp:
        staged = Path(snap_tmp) / "snapshot"
        copy_platform(live, staged / "platform")
        manifest = dict(
            release=name,
            created=datetime.now(timezone.utc).isoformat(),
            notes=label,
            frontend_sha256=hashlib.sha256(
                (live / "frontend/dist/index.html").read_bytes()).hexdigest(),
        )
        tree = hashlib.sha256()
        for path in sorted((staged / "platform").rglob("*")):
            if path.is_file():
                tree.update(str(path.relative_to(staged)).encode() + b"\0"
                            + hashlib.sha256(path.read_bytes()).digest())
        manifest["platform_sha256"] = tree.hexdigest()
        (staged / "release.json").write_text(json.dumps(manifest, indent=2))
        staged.rename(archive)
    snapshots = sorted(
        (p for p in versions.iterdir()
         if p.is_dir() and {f.name for f in p.iterdir()} == {"platform", "release.json"}),
        key=lambda p: p.stat().st_mtime_ns,
    )
    for path in snapshots[:-4]:
        dest = root / "_trash/versions"
        dest.mkdir(parents=True, exist_ok=True)
        path.rename(dest / path.name)


def spawn_background_snapshot(root, name, label):
    """Detach snapshot hashing via sbatch so it survives the promote job cgroup."""
    root = root.resolve()
    jobs = root / "data/artifacts/jobs" / f"snapshot-{name}"
    jobs.mkdir(parents=True, exist_ok=True)
    log_path = jobs / "snapshot-job.log"
    runner = jobs / "run_snapshot.sh"
    script = Path(__file__).resolve()
    py = sys.executable
    runner.write_text(
        "#!/bin/bash\n"
        "set -euo pipefail\n"
        f'"{py}" "{script}" write-snapshot "{label}" --root "{root}" '
        f'--snapshot-name "{name}"\n'
        f'chgrp -R habib-lab "{root / "versions" / name}" || true\n'
        f'chmod -R u+rwX,g+rwX,o-rwx "{root / "versions" / name}" || true\n',
        encoding="utf-8",
    )
    runner.chmod(0o770)
    job = subprocess.check_output(
        [
            "sbatch", "--parsable",
            "-p", "elscn.q", "-c", "2", "--mem=8G", "-t", "00:30:00",
            "-J", f"pixcell-snap-{label[:20]}",
            "-o", str(log_path),
            str(runner),
        ],
        text=True,
    ).strip().split(";")[0]
    (jobs / "snapshot.job").write_text(job + "\n")
    return log_path


def _scancel_prior_pilot(state):
    """Best-effort stop of the previous pilot so a forced promote can bind the port."""
    for filename in ("service.job", "service.next"):
        path = state / filename
        if not path.is_file():
            continue
        job = path.read_text().strip()
        if job:
            subprocess.run(["scancel", job], check=False)


def run(root, action, label, snapshot_name=None):
    root = root.resolve()
    if action == "check":
        fast_layout_check(root)
        print(f"Fast layout check OK at {root}")
        return
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", label):
        raise ValueError("Use a simple release label")
    main = root / "main"
    if (root / "current").resolve() != main:
        raise ValueError("Complete the initial six-folder migration first")
    state = root / "data/runtime"
    versions = root / "versions"
    name = snapshot_name or (datetime.now().strftime("%Y-%m-%d_") + label)
    archive = versions / name
    live = main / "platform"

    if action == "write-snapshot":
        write_version_snapshot(root, live, archive, name, label)
        print(f"Wrote snapshot {name}")
        return

    source = (root / "development" if action == "promote" else versions / label) / "platform"
    if action == "promote":
        fast_layout_check(root)
        if archive.exists():
            raise ValueError(f"Snapshot exists: {name}")
    if action == "rollback" and (not source.parent.is_dir() or
            {p.name for p in source.parent.iterdir()} != {"release.json", "platform"}):
        raise ValueError("Snapshot manifest is missing")

    with (state / "service.lock").open("a") as lock, tempfile.TemporaryDirectory(dir=main) as tmp:
        fcntl.flock(lock, fcntl.LOCK_EX)
        pending = Path(tmp) / "platform"
        copy_platform(source, pending)
        # Force promote: do not wait for idle clients/workers; stop prior pilot if recorded.
        _scancel_prior_pilot(state)
        old = Path(tmp) / "previous"
        live.rename(old)
        job = None
        try:
            pending.rename(live)
            job = subprocess.check_output([
                "sbatch", "--parsable", "-p", "elscn.q", "-c", "2", "--mem=4G", "-t", "08:00:00",
                "-J", "astroseg-pilot", "-o", str(state / "service-%j.log"),
                str(live / "scripts/serve_pilot.sh"), str(main), str(state)], text=True).strip().split(";")[0]
            (state / "service.job").write_text(job + "\n")
        except BaseException:
            if job:
                subprocess.run(["scancel", job], check=True)
            if live.exists():
                live.rename(Path(tmp) / "failed")
            old.rename(live)
            raise
        snap_log = None
        if action == "promote":
            snap_log = spawn_background_snapshot(root, name, label)
        msg = f"Serving {source.parent.name} as main in Slurm job {job}"
        if snap_log is not None:
            msg += f"; versions snapshot {name} running in background ({snap_log})"
        print(msg)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action",
        choices=["promote", "rollback", "check", "write-snapshot"],
        help="promote/rollback swap main; check is a seconds-only layout gate; "
             "write-snapshot is the detached versions/ worker",
    )
    parser.add_argument(
        "label",
        nargs="?",
        default="",
        help="Release label (promote/rollback/write-snapshot) or omitted for check",
    )
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument(
        "--snapshot-name",
        default=None,
        help="Full versions/ folder name for write-snapshot (YYYY-MM-DD_label)",
    )
    args = parser.parse_args()
    os.umask(0o007)
    if args.action == "check":
        run(args.root, args.action, "")
    elif not args.label:
        parser.error(f"{args.action} requires a label")
    else:
        run(args.root, args.action, args.label, snapshot_name=args.snapshot_name)
