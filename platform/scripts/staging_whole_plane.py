"""Drive whole-plane Stage-1 runs and the commit/delete/undo cycle on the staging app.

Needs a loopback tunnel to the staging app and a token (STG_TOKEN), e.g. from the
single-use SSH grant used by open_stage1_staging.ps1. Only talks to the staging API.

  python staging_whole_plane.py overview
  python staging_whole_plane.py run <family> [--stack S --plane P]
  python staging_whole_plane.py wait <job>
  python staging_whole_plane.py cycle <job> [--threshold 0.4] [--commit]
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request

BASE = os.environ.get("STG_BASE", "http://127.0.0.1:18781")
TOKEN = os.environ["STG_TOKEN"]


def call(method, path, body=None):
    request = urllib.request.Request(
        BASE + path,
        method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Authorization": "Bearer " + TOKEN, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=900) as response:
            return json.loads(response.read() or "null")
    except urllib.error.HTTPError as error:
        raise SystemExit(f"{method} {path} -> {error.code} {error.read().decode()[:400]}")


def pick_stack(args):
    projects = call("GET", "/api/projects")
    for project in projects:
        for stack in call("GET", f"/api/projects/{project['id']}")["stacks"]:
            detail = call("GET", f"/api/stacks/{stack['id']}")
            if args.stack and detail["id"] != args.stack:
                continue
            plane = next((p for p in detail["planes"] if not args.plane or p["id"] == args.plane), None)
            if plane:
                return project, detail, plane
    raise SystemExit("no stack found")


def overview(args):
    for project in call("GET", "/api/projects"):
        print("project", project["id"], project["name"])
        for stack in call("GET", f"/api/projects/{project['id']}")["stacks"]:
            detail = call("GET", f"/api/stacks/{stack['id']}")
            print("  stack", detail["id"], detail["name"], "tiles", detail.get("detector_tile_size"), detail.get("detector_overlap"))
            for plane in detail["planes"]:
                runs = call("GET", f"/api/stacks/{detail['id']}/planes/{plane['id']}/detector-runs")
                print("    plane", plane["id"], plane.get("filename"), plane["width"], "x", plane["height"], "runs", len(runs))
                for run in runs[:12]:
                    print("      ", run["id"], run["family"], run["scope"], run["status"], f"{run['completed']}/{run['total']}", run["created_at"])


def run(args):
    project, stack, plane = pick_stack(args)
    models = call("GET", f"/api/projects/{project['id']}/box-detectors")["models"]
    model = next(m for m in models if m["architecture"] == args.family and not m.get("parent_model_id"))
    grid = call(
        "GET",
        f"/api/stacks/{stack['id']}/planes/{plane['id']}/detection-tiles?tile_size={stack['detector_tile_size']}&overlap={stack['detector_overlap']}",
    )
    tile = grid["tiles"][0]["id"]
    job = call("POST", f"/api/detection-tiles/{tile}/detector-runs", dict(model_id=model["id"], family=args.family, scope="plane"))
    print(json.dumps(dict(job=job, stack=stack["id"], plane=plane["id"], model=model["id"], tiles=len(grid["tiles"]))))


def wait(args):
    project, stack, plane = pick_stack(args)
    start = time.time()
    while True:
        rows = call("GET", f"/api/stacks/{stack['id']}/planes/{plane['id']}/detector-runs")
        row = next((r for r in rows if r["id"] == args.job), None)
        if not row:
            raise SystemExit("run not found")
        print(f"{time.time() - start:7.0f}s {row['status']} {row['completed']}/{row['total']} {row.get('error') or ''}", flush=True)
        if row["status"] in {"completed", "failed", "canceled"}:
            return
        time.sleep(args.every)


def timed(label, method, path, body=None):
    start = time.time()
    out = call(method, path, body)
    print(f"{label}: {time.time() - start:.1f}s", json.dumps({k: v for k, v in out.items() if k != "tiles" and k != "tile"}) if isinstance(out, dict) else out, flush=True)
    return out


def cycle(args):
    _, stack, _ = pick_stack(args)
    base = f"/api/stacks/{stack['id']}/detector-runs/{args.job}"
    prepare_start = time.time()
    before = timed("summary", "GET", f"{base}/summary?threshold={args.threshold}")
    while before.get("preparing"):
        time.sleep(5)
        before = call("GET", f"{base}/summary?threshold={args.threshold}")
    print(f"results ready after {time.time() - prepare_start:.0f}s")
    before = timed("summary (ready)", "GET", f"{base}/summary?threshold={args.threshold}")
    per_tile = [(t, c["pending"]) for t, c in before["tiles"].items()]
    print("tiles with pending:", sum(1 for _, p in per_tile if p), "max on one tile:", max(p for _, p in per_tile))
    if not args.commit:
        return
    timed("commit", "POST", f"{base}/commit", dict(threshold=args.threshold))
    timed("summary after commit", "GET", f"{base}/summary?threshold={args.threshold}")
    timed("repeat commit", "POST", f"{base}/commit", dict(threshold=args.threshold))
    timed("undo", "POST", f"{base}/undo-commit")
    timed("summary after undo", "GET", f"{base}/summary?threshold={args.threshold}")
    if args.discard:
        timed("discard", "POST", f"{base}/discard", dict(threshold=args.threshold))
        timed("summary after discard", "GET", f"{base}/summary?threshold={args.threshold}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("overview", "run", "wait", "cycle"):
        p = sub.add_parser(name)
        p.add_argument("--stack")
        p.add_argument("--plane")
        if name == "run":
            p.add_argument("family")
        if name in {"wait", "cycle"}:
            p.add_argument("job")
        if name == "wait":
            p.add_argument("--every", type=int, default=30)
        if name == "cycle":
            p.add_argument("--threshold", type=float, default=0.4)
            p.add_argument("--commit", action="store_true")
            p.add_argument("--discard", action="store_true")
    ns = parser.parse_args()
    globals()[ns.command](ns)
