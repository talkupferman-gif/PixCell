#!/usr/bin/env python3
"""Bulk-register converted LIF stacks (stack.json manifests) into AstroSeg Annotator projects via the REST API.

* One project per group (default: one per source LIF + pack, e.g. "LIF 140126_pltAF astro").
* Project ``source_folder`` = the converted-data root, which MUST be under the target instance's
  ``source.permitted_roots``. Plane ``filename`` is the path relative to that root.
* Pixel size, z_um, plane order come from stack.json (never the 0.25 um API default); after creation each
  stack is read back and compared with the manifest.
* Idempotent: stacks (by name = stack_id) that already exist in the project are skipped.

Usage
  ANNOTATOR_PASSWORD=... register_converted_stacks.py --base-url http://127.0.0.1:8000 --username admin \
      --stack-root /path/lif/lif_converted [--group-by lif_pack|lif|pack|all] [--dry-run]

Never point this at the live pilot without the pilot owner's approval.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path


def collect_stacks(stack_root: Path, packs: list[str] | None = None) -> list[dict]:
    items = []
    for sj in sorted(stack_root.rglob("stack.json")):
        if not (sj.parent / "COMPLETE.json").is_file():
            print(f"skip (incomplete): {sj.parent}")
            continue
        m = json.loads(sj.read_text(encoding="utf-8"))
        if packs and m.get("pack") not in packs:
            continue
        items.append({"dir": sj.parent, "manifest": m})
    return items


def group_key(m: dict, group_by: str) -> str:
    lif = Path(m.get("source_lif", "unknown")).stem
    pack = m.get("pack", "stack")
    return {"lif_pack": f"LIF {lif} {pack}", "lif": f"LIF {lif}", "pack": f"LIF {pack}", "all": "LIF all"}[group_by]


def stack_payload(item: dict, source_root: Path) -> dict:
    m = item["manifest"]
    planes = []
    for i, p in enumerate(m["planes"]):
        if p["path"] is None:
            planes.append({"order_index": i, "z_um": p["z_um"], "filename": None, "missing": True})
        else:
            rel = (item["dir"] / p["path"]).resolve().relative_to(source_root.resolve())
            planes.append({"order_index": i, "z_um": p["z_um"], "filename": rel.as_posix(), "missing": False})
    px, py = m["pixel_size_um"]
    return {
        "name": m["stack_id"],
        "planes": planes,
        "pixel_size_x_um": px,
        "pixel_size_y_um": py,
        "notes": json.dumps({
            "source_lif": m.get("source_lif"), "source_element": m.get("source_element"),
            "pack": m.get("pack"), "channels": m.get("channels"), "z_step_um": m.get("z_step_um"),
            "z_flipped": m.get("z_flipped"), "ids_are_placeholders": m.get("ids_are_placeholders"),
            "donor_id": m["donor_id"], "specimen_id": m["specimen_id"], "split": m["split"],
            "modality": m["modality"], "depth_mode": m["depth_mode"],
        }),
    }


def login(client, username: str, password: str, prefix: str = "/api") -> dict:
    r = client.post(f"{prefix}/auth/login", json={"username": username, "password": password})
    r.raise_for_status()
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def register(client, headers: dict, stack_root: Path, source_root: Path | None = None, *,
             group_by: str = "lif_pack", packs: list[str] | None = None, prefix: str = "/api",
             detector_tile_size: int | None = None, detector_overlap: int | None = None,
             dry_run: bool = False, log=print) -> dict:
    stack_root = Path(stack_root)
    source_root = Path(source_root or stack_root)
    items = collect_stacks(stack_root, packs)
    groups: dict[str, list[dict]] = {}
    for it in items:
        groups.setdefault(group_key(it["manifest"], group_by), []).append(it)
    report = {"projects": {}, "problems": []}
    existing = {p["name"]: p["id"] for p in client.get(f"{prefix}/projects", headers=headers).json()}
    for name, members in sorted(groups.items()):
        donors = {m["manifest"]["donor_id"] for m in members}
        specimens = {m["manifest"]["specimen_id"] for m in members}
        packs_in = {m["manifest"].get("pack") for m in members}
        log(f"== project {name!r}: {len(members)} stack(s)")
        if dry_run:
            for m in members:
                log(f"   would register {m['manifest']['stack_id']} ({len(m['manifest']['planes'])} planes)")
            continue
        pid = existing.get(name)
        if pid is None:
            body = {
                "name": name,
                "description": "Converted from Leica LIF by lif_to_stacks.py (packed engineered RGB, optical z-stack)",
                "source_folder": str(source_root),
                "donor_id": next(iter(donors)) if len(donors) == 1 else "",
                "specimen_id": next(iter(specimens)) if len(specimens) == 1 else "",
                "stain": "IF packed " + "/".join(sorted(p for p in packs_in if p)),
            }
            if detector_tile_size:
                body["detector_tile_size"] = detector_tile_size
            if detector_overlap is not None:
                body["detector_overlap"] = detector_overlap
            r = client.post(f"{prefix}/projects", json=body, headers=headers)
            if r.status_code >= 400:
                report["problems"].append(f"project {name}: {r.status_code} {r.text[:200]}")
                log(f"   FAILED to create project: {r.status_code} {r.text[:200]}")
                continue
            pid = r.json()["id"]
            existing[name] = pid
        proj = client.get(f"{prefix}/projects/{pid}", headers=headers).json()
        have = {s["name"] for s in proj["stacks"]}
        rep = report["projects"].setdefault(name, {"id": pid, "stacks": {}})
        for it in members:
            m = it["manifest"]
            if m["stack_id"] in have:
                log(f"   exists, skipping {m['stack_id']}")
                rep["stacks"][m["stack_id"]] = "exists"
                continue
            payload = stack_payload(it, source_root)
            r = client.post(f"{prefix}/projects/{pid}/stacks", json=payload, headers=headers)
            if r.status_code >= 400:
                report["problems"].append(f"stack {m['stack_id']}: {r.status_code} {r.text[:200]}")
                log(f"   FAILED {m['stack_id']}: {r.status_code} {r.text[:200]}")
                continue
            sid = r.json()["id"]
            back = client.get(f"{prefix}/stacks/{sid}", headers=headers).json()
            problems = []
            if [back["pixel_size_x_um"], back["pixel_size_y_um"]] != m["pixel_size_um"]:
                problems.append(f"pixel size {back['pixel_size_x_um']},{back['pixel_size_y_um']} != {m['pixel_size_um']}")
            if len(back["planes"]) != len(m["planes"]):
                problems.append("plane count mismatch")
            for bp, mp in zip(back["planes"], m["planes"]):
                if abs((bp["z_um"] or 0) - mp["z_um"]) > 1e-9:
                    problems.append(f"z_um mismatch at plane {bp['order_index']}")
                    break
                if (bp["width"], bp["height"]) != tuple(m["dimensions_xy"]):
                    problems.append(f"plane {bp['order_index']} dims {bp['width']}x{bp['height']} != {m['dimensions_xy']}")
                    break
            rep["stacks"][m["stack_id"]] = {"id": sid, "problems": problems}
            report["problems"] += [f"{m['stack_id']}: {p}" for p in problems]
            log(f"   registered {m['stack_id']} -> {sid} {'OK' if not problems else problems}")
    return report


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base-url", required=True)
    ap.add_argument("--username", required=True)
    ap.add_argument("--password-env", default="ANNOTATOR_PASSWORD")
    ap.add_argument("--stack-root", required=True)
    ap.add_argument("--source-root", help="project source_folder (default: stack-root)")
    ap.add_argument("--group-by", choices=["lif_pack", "lif", "pack", "all"], default="lif_pack")
    ap.add_argument("--packs", nargs="*")
    ap.add_argument("--detector-tile-size", type=int)
    ap.add_argument("--detector-overlap", type=int)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    import httpx

    with httpx.Client(base_url=args.base_url, timeout=120) as client:
        headers = login(client, args.username, os.environ[args.password_env])
        report = register(client, headers, Path(args.stack_root), Path(args.source_root) if args.source_root else None,
                          group_by=args.group_by, packs=args.packs, detector_tile_size=args.detector_tile_size,
                          detector_overlap=args.detector_overlap, dry_run=args.dry_run)
    print(json.dumps({"problems": report["problems"]}, indent=1))
    return 1 if report["problems"] else 0


if __name__ == "__main__":
    sys.exit(main())
