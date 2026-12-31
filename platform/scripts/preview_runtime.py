"""Create a private read-only PixCell preview in a separate Slurm allocation."""
import argparse
import copy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import time

import yaml

SCRIPT = Path(__file__).resolve()
FILES = {
    "projects": ("thumbnail_path",),
    "stack_planes": ("absolute_path",),
    "cell_plane_masks": ("mask_path", "soma_path"),
    "cell_sets": ("path",),
    "snapshots": ("path",),
    "suggestion_sets": ("path",),
}


def snapshot(project, state, release):
    live = project / "runtimes/live"
    managed = live / "storage"
    cfg = yaml.safe_load((live / "config.yaml").read_text())
    original = live / "annotator.db"
    if cfg["database"]["url"] != f"sqlite:///{original}" or Path(cfg["storage"]["root"]) != managed:
        raise RuntimeError("The preview needs the verified live SQLite and asset paths.")
    database = state / "annotator.db"
    copies = state / "storage/assets"
    copies.mkdir(parents=True)
    cached = {}
    legacy = project / ".pilot"
    def current_path(path):
        name = Path(path)
        if name.is_relative_to(legacy):
            return str(live / name.relative_to(legacy))
        return path

    def linked_png(source, destination):
        if Path(source).suffix.lower() in {".png", ".npy"} and Path(source).is_relative_to(managed):
            try:
                os.link(source, destination)
                return destination
            except OSError:
                pass
        return shutil.copy2(source, destination)

    def freeze(path, original_image):
        p = Path(path)
        if not p.exists():
            raise RuntimeError(f"Preview source is missing: {p}")
        if original_image and not p.is_relative_to(live):
            return path
        if path in cached:
            return cached[path]
        target = copies / str(len(cached)) / p.name
        target.parent.mkdir()
        if p.is_dir():
            shutil.copytree(p, target, copy_function=linked_png)
        elif original_image:
            os.link(p, target)
        else:
            linked_png(p, target)
        cached[path] = str(target)
        return str(target)

    lock = sqlite3.connect(original, timeout=30)
    try:
        lock.execute("BEGIN IMMEDIATE")
        captured = datetime.now(timezone.utc).isoformat()
        with sqlite3.connect(original.as_uri() + "?mode=ro", uri=True) as source, sqlite3.connect(database) as dest:
            source.backup(dest)
            for table, columns in FILES.items():
                for col in columns:
                    rows = dest.execute(f"SELECT rowid, {col} FROM {table} WHERE {col} IS NOT NULL").fetchall()
                    for key, path in rows:
                        if path:
                            replacement = freeze(current_path(path), table == "stack_planes")
                            dest.execute(f"UPDATE {table} SET {col}=? WHERE rowid=?", (replacement, key))
            dest.execute("DELETE FROM jobs")
            for key, folder in dest.execute("SELECT id, source_folder FROM projects").fetchall():
                dest.execute("UPDATE projects SET source_folder=? WHERE id=?", (current_path(folder), key))
    finally:
        lock.close()

    config = copy.deepcopy(cfg)
    config["database"]["url"] = f"sqlite:///{database}"
    config["storage"]["root"] = str(state / "storage")
    config["app"]["frontend_dist"] = str(release / "platform/frontend/dist")
    config["app"]["secret_key"] = secrets.token_urlsafe(48)
    (state / "config.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")
    (state / "capture").write_text(captured, encoding="utf-8")


async def app(scope, receive, send):
    from annotator_platform.app import app as historical_app
    from starlette.responses import PlainTextResponse

    if scope["type"] == "websocket":
        await send({"type": "websocket.close", "code": 1008})
        return
    if scope["type"] == "http":
        method, path = scope["method"], scope["path"]
        if method not in {"GET", "HEAD", "OPTIONS"} and (method, path) not in {
            ("POST", "/api/auth/ssh-login"), ("POST", "/api/auth/login"),
        }:
            await PlainTextResponse("This PixCell preview is read-only.", status_code=403)(scope, receive, send)
            return
        if path == "/preview-label":
            await PlainTextResponse(os.environ["PIXCELL_PREVIEW_LABEL"])(scope, receive, send)
            return
        # Add a status strip to historical HTML while leaving frontend assets intact.
        if not path.startswith(("/api/", "/assets/")):
            async def labelled(message):
                if message["type"] == "http.response.start":
                    message["headers"] = [(k, v) for k, v in message["headers"] if k != b"content-length"]
                if message["type"] == "http.response.body" and message.get("body", b"").startswith(b"<!"):
                    import html
                    label = html.escape(os.environ["PIXCELL_PREVIEW_LABEL"]).encode()
                    message["body"] = message["body"].replace(
                        b"<body>", b'<body><aside style="background:#18304b;color:white;padding:8px">' + label + b"</aside>", 1)
                await send(message)
            await historical_app(scope, receive, labelled)
            return
    await historical_app(scope, receive, send)


def status(state):
    job_file = state / "job"
    port_file = state / "port"
    if not job_file.exists():
        return {"state": "ENDED"}
    job = job_file.read_text().strip()
    result = subprocess.run(["squeue", "-j", job, "-h", "-o", "%T|%N"], capture_output=True, text=True)
    row = result.stdout.strip()
    if result.returncode and "invalid job" not in result.stderr.lower():
        raise RuntimeError(result.stderr.strip())
    if not row:
        return {"state": "ENDED"}
    job_state, node = row.split("|", 1)
    if job_state != "RUNNING" or not port_file.is_file() or not (state / "capture").is_file():
        return {"state": job_state}
    return {"state": job_state, "node": node, "port": int(port_file.read_text()),
            "captured": (state / "capture").read_text(), "job": job}


def serve(project, state, release):
    os.umask(0o077)
    snapshot(project, state, release)
    with socket.socket() as listener:
        listener.bind(("0.0.0.0", 0))
        port = listener.getsockname()[1]
    label = f"Read-only preview · {release.name} · { (state / 'capture').read_text() }"
    env = dict(os.environ, ANNOTATOR_CONFIG=str(state / "config.yaml"),
               PIXCELL_PREVIEW_LABEL=label, PIXCELL_RELEASE_ROOT=str(release))
    service = subprocess.Popen([
        "bwrap", "--die-with-parent", "--ro-bind", "/", "/", "--dev", "/dev",
        "--proc", "/proc", "--tmpfs", "/tmp", "--tmpfs", str(project / "runtimes/live/storage"),
        "--ro-bind", "/dev/null", str(project / "runtimes/live/annotator.db"),
        "--ro-bind", "/dev/null", str(project / "runtimes/live/config.yaml"),
        "--bind", str(state), str(state), "--chdir", str(release / "platform"),
        str(release / "venv/bin/python"), "-m", "uvicorn", "preview_runtime:app",
        "--app-dir", str(state), "--host", "0.0.0.0", "--port", str(port),
        "--workers", "1", "--no-proxy-headers",
    ], env=env)
    (state / "port").write_text(str(port), encoding="utf-8")
    try:
        while service.poll() is None and time.time() - (state / "lease").stat().st_mtime < 300:
            time.sleep(5)
        if service.poll() not in (0, None):
            raise SystemExit(service.returncode)
    finally:
        if service.poll() is None:
            service.terminate()
            service.wait(timeout=15)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("action", choices=("list", "start", "status", "grant", "stop", "serve"))
    parser.add_argument("client", nargs="?")
    parser.add_argument("release", nargs="?")
    args = parser.parse_args()
    os.umask(0o077)
    project = args.project.resolve(strict=True)
    versions = project / "versions"
    live = project / "runtimes/live"
    ledger = live / "release-history.json"
    if ledger.is_file():
        names = json.loads(ledger.read_text())["history"]
    else:
        names = []
    active = (project / "current").resolve()
    available = [name for name in names if (versions / name).is_dir()
                 and (versions / name).resolve() == versions / name and versions / name != active]
    if args.action == "list":
        print(json.dumps(available))
        return
    if not re.fullmatch(r"[a-f0-9]{32}", args.client or ""):
        parser.error("Invalid preview session ID")
    root = live / "previews"
    private_umask = os.umask(0o007)
    try:
        root.mkdir(mode=0o2770, exist_ok=True)
    finally:
        os.umask(private_umask)
    state = root / args.client
    if args.action == "start":
        if args.release not in available:
            parser.error("Select an available older release.")
        release = versions / args.release
        if not (release / "venv/bin/python").is_file() or not (release / "platform/frontend/dist").is_dir():
            parser.error("This release is missing its runtime or built frontend.")
        state.mkdir()
        shutil.copy2(SCRIPT, state / "preview_runtime.py")
        (state / "lease").touch()
        (state / "release").write_text(args.release, encoding="utf-8")
        job = subprocess.check_output([
            "sbatch", "--parsable", "--partition=elscn.q", "--time=02:00:00",
            "--nodes=1", "--ntasks=1", "--cpus-per-task=2", "--mem=4G",
            f"--comment=pixcell-preview:{args.release}", f"--output={state}/preview.log",
            "--wrap", __import__("shlex").join([sys.executable, str(state / "preview_runtime.py"),
                                  str(project), "serve", args.client, args.release]),
        ], text=True).strip().split(";")[0]
        (state / "job").write_text(job, encoding="utf-8")
        print(json.dumps({"job": job}))
        return
    if args.action == "serve":
        serve(project, state, versions / args.release)
        return
    if args.action == "status":
        if state.is_dir():
            (state / "lease").touch()
        print(json.dumps(status(state)))
    elif args.action == "grant":
        release = versions / (state / "release").read_text()
        config = dict(os.environ, ANNOTATOR_CONFIG=str(state / "config.yaml"))
        result = subprocess.check_output(
            [str(release / "venv/bin/python"), str(release / "platform/scripts/issue_pilot_login.py")],
            env=config, text=True,
        )
        print(json.dumps({"grant": result.strip().splitlines()[-1]}))
    elif args.action == "stop" and state.is_dir():
        running = status(state)
        if running["state"] != "ENDED":
            subprocess.run(["scancel", (state / "job").read_text().strip()], check=True)
            for _ in range(20):
                if status(state)["state"] == "ENDED":
                    break
                time.sleep(1)
        if status(state)["state"] == "ENDED":
            shutil.rmtree(state)


if __name__ == "__main__":
    main()
