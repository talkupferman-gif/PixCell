"""Audit and repair the December 2026 PixCell cluster move. Dry run by default."""
import argparse
from collections import Counter
import json
from pathlib import Path
import sqlite3

COLUMNS = {
    "projects": ("source_folder", "thumbnail_path"),
    "stack_planes": ("absolute_path",),
    "cell_plane_masks": ("mask_path", "soma_path"),
    "cell_sets": ("path", "meta_json"),
    "snapshots": ("path",),
    "models": ("checkpoint_path",),
    "jobs": ("log_path", "output_path", "config_json"),
    "annotation_ops": ("payload_json",),
    "suggestion_sets": ("path",),
    "cascade_items": ("payload",),
    "cascade_events": ("before", "after"),
}
JSON_COLUMNS = {"meta_json", "config_json", "payload_json", "payload", "before", "after"}


def resolver(project, missing):
    moves = {".pilot": "runtimes/live", "CellSAM": "models",
             "lif_converted": "lif/lif_converted", "lif_env": "lif/lif_env",
             "Lab_Development_LIF": "lif/Lab_Development_LIF"}

    def resolve(value):
        if isinstance(value, dict):
            return {key: resolve(item) for key, item in value.items()}
        if isinstance(value, list):
            return [resolve(item) for item in value]
        if isinstance(value, str):
            for old, new in moves.items():
                prefix = str(project / old)
                if value == prefix or value.startswith(prefix + "/"):
                    destination = str(project / new) + value[len(prefix):]
                    if not Path(destination).exists():
                        missing.add(destination)
                        return value
                    return destination
        return value

    return resolve


def run(database, project, apply=False, backup=None):
    if apply and (backup is None or backup.exists()):
        raise ValueError("Apply requires a new backup filename")
    missing = set()
    resolve = resolver(project, missing)
    counts = Counter()
    uri = database.resolve().as_uri() + ("?mode=rw" if apply else "?mode=ro")
    with sqlite3.connect(uri, uri=True, timeout=30) as db:
        if apply:
            # The operator stops the service and writers before running apply.
            with backup.open("xb"):
                pass
            backup.chmod(0o660)
            with sqlite3.connect(backup) as output:
                db.backup(output)
            db.execute("BEGIN IMMEDIATE")
        for table, candidates in COLUMNS.items():
            present = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
            for col in present.intersection(candidates):
                rows = db.execute(f'SELECT rowid, "{col}" FROM "{table}" WHERE "{col}" IS NOT NULL')
                for row_id, value in rows.fetchall():
                    if col in JSON_COLUMNS:
                        original = json.loads(value)
                        revised = resolve(original)
                        updated = value if revised == original else json.dumps(revised)
                    else:
                        updated = resolve(value)
                    if updated != value:
                        counts[f"{table}.{col}"] += 1
                        if apply:
                            db.execute(f'UPDATE "{table}" SET "{col}"=? WHERE rowid=?', (updated, row_id))
        if apply and missing:
            raise ValueError(f"Unresolved destinations ({len(missing)}); transaction rolled back")
        if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise ValueError("SQLite quick_check failed")
    return {"changed": dict(counts), "unresolved": sorted(missing)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("--database", type=Path)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--backup", type=Path)
    args = parser.parse_args()
    project = args.project.resolve(strict=True)
    database = args.database or project / "runtimes/live/annotator.db"
    report = run(database, project, args.apply, args.backup)
    print(json.dumps(report, indent=2))
    return 1 if report["unresolved"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
