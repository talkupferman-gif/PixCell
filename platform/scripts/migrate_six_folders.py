"""Copy a stopped deployment or rehearsal catalog into a fresh six-folder data tree."""
import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import zlib

import yaml


def migrate(project, target, sources, release):
    live = project / "runtimes/live"
    storage = live / "storage"
    if target.exists() and any(target.iterdir()):
        raise ValueError(f"Destination must be empty: {target}")
    target.mkdir(parents=True, exist_ok=True)
    backup = target / "backups" / f"annotator-{datetime.now():%Y%m%d-%H%M%S}.db"
    backup.parent.mkdir()
    with sqlite3.connect((live / "annotator.db").as_uri() + "?mode=ro", uri=True) as original:
        with sqlite3.connect(backup) as saved:
            original.backup(saved)
    database = target / "annotator.db"
    shutil.copy2(backup, database)
    db = sqlite3.connect(database)
    aliases = {}
    def relocate(old, new):
        aliases[str(old)] = str(new)
        aliases[str(old).replace("/runtimes/live/", "/.pilot/")] = str(new)

    for old, new in {
        "masks": "working/masks", "cell-history": "working/history",
        "jobs": "artifacts/jobs", "tiles": "artifacts/cache/tiles",
        "detector-index": "artifacts/detector-index", "dataset_requests": "artifacts/dataset_requests",
        "simple_datasets": "artifacts/simple_datasets", "cascade_inputs": "artifacts/cascade_inputs",
        "snapshots": "longterm/freezes", "cascade_datasets": "longterm/freezes/cascade",
    }.items():
        src, dst = storage / old, target / new
        if src.exists():
            shutil.copytree(src, dst, dirs_exist_ok=True)
        relocate(src, dst)
    cells = list(db.execute("SELECT id, project_id, source_stack_id, source_tile_id, path FROM cell_sets"))
    for cell, proj, stack, tile, path in cells:
        src = Path(path)
        dst = target / "working/projects" / proj
        dst = dst / "stacks" / stack / "tiles" / tile / "stage2" / cell if tile and stack else dst / "imports" / cell
        if not src.is_dir():
            raise FileNotFoundError(src)
        initial = target / "working/history" / cell / "initial"
        shutil.copytree(src, initial)
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.symlink_to(initial, target_is_directory=True)
        relocate(src, initial)
    if (live / "synthetic").exists():
        if sources.exists():
            raise FileExistsError(sources)
        shutil.copytree(live / "synthetic", sources)
        relocate(live / "synthetic", sources)
    exported = project / "Single_Cell_Images"
    if exported.is_dir():
        export = target / "longterm/exports/Single_Cell_Images"
        shutil.copytree(exported, export)
        relocate(exported, export)
    runtime = target / "runtime"
    runtime.mkdir()
    for src in live.iterdir():
        if src.is_file() and (src.name in {"port", "bind-host"} or src.suffix == ".log"):
            shutil.copy2(src, runtime / src.name)
    (runtime / "clients").mkdir()
    (runtime / "ssh-login").mkdir(mode=0o770)
    # Include old prefix spellings inside JSON fields and compressed stack checkpoints.
    pattern = re.compile("|".join(re.escape(s) for s in sorted(aliases, key=len, reverse=True)) + r'(?=/|["\s]|$)')
    def rewrite(s):
        result = pattern.sub(lambda m: aliases[m.group()], s)
        return re.sub(re.escape(str(project)) + r"/\.releases/[^/\s\x22]+/astroseg(?=/|[\s\x22]|$)",
                      lambda _: str(project / "current/astroseg"), result)
    for table, in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall():
        cols = [c[1] for c in db.execute(f'PRAGMA table_info("{table}")')]
        for row in db.execute(f'SELECT rowid,* FROM "{table}"').fetchall():
            for key, val in zip(cols, row[1:]):
                if isinstance(val, str):
                    new = rewrite(val)
                elif table == "stack_history_entries" and key == "payload":
                    old = zlib.decompress(val).decode()
                    changed = rewrite(old)
                    new = val if changed == old else zlib.compress(changed.encode())
                else:
                    continue
                if new != val:
                    db.execute(f'UPDATE "{table}" SET "{key}"=? WHERE rowid=?', (new, row[0]))
    for cell, folder, raw in db.execute("SELECT id,path,meta_json FROM cell_sets").fetchall():
        folder = Path(folder)
        meta = json.loads(raw)
        for key in meta.get("planes", {}):
            mask = folder / "mask" / f"{key}.png"
            current = meta.setdefault("current_mask", {})
            if mask.is_file():
                dest = folder / "masks" / key / "v001.png"
                dest.parent.mkdir(parents=True)
                mask.rename(dest)
                current[key] = dest.name
                meta.setdefault("mask_versions", {})[key] = [dest.name]
                meta.setdefault("mask_sequence", {})[key] = 1
            else:
                current[key] = None
        # Historical records also use this folder. Their metadata predates versioned masks.
        (folder / "meta.json").write_text(json.dumps(meta, indent=2))
        db.execute("UPDATE cell_sets SET meta_json=? WHERE id=?", (json.dumps(meta), cell))
    # Saved rows must compare equal to the migrated live rows on restore/undo.
    def fix_cell_rows(value):
        if isinstance(value, list):
            for part in value:
                fix_cell_rows(part)
        elif isinstance(value, dict):
            if "path" in value and "meta_json" in value and "source_tile_id" in value:
                manifest = Path(value["path"]) / "meta.json"
                if not manifest.exists():
                    raise FileNotFoundError(manifest)
                disk = json.loads(manifest.read_text())
                saved = json.loads(value["meta_json"])
                for k in ("current_mask", "mask_versions", "mask_sequence"):
                    if k in disk:
                        saved[k] = disk[k]
                value["meta_json"] = json.dumps(saved)
            else:
                for part in value.values():
                    fix_cell_rows(part)
    for ident, blob in db.execute("SELECT id,payload FROM stack_history_entries").fetchall():
        state = json.loads(zlib.decompress(blob))
        fix_cell_rows(state)
        db.execute("UPDATE stack_history_entries SET payload=? WHERE id=?",
                   (zlib.compress(json.dumps(state).encode()), ident))
    for base in ("artifacts", "longterm/freezes"):
        for path in (target / base).rglob("*.json"):
            raw = path.read_text()
            updated = rewrite(raw)
            if raw != updated:
                path.write_text(updated)
    cfg = yaml.safe_load(rewrite((live / "config.yaml").read_text()))
    cfg["storage"].update(root=str(target), six_folder_layout=True)
    cfg["database"]["url"] = "sqlite:///" + str(database)
    cfg["app"]["frontend_dist"] = str(release / "platform/frontend/dist")
    cfg["astroseg"].update(package_path=str(release / "astroseg"), detector_model_root=str(project / "models"),
                           detector_runtime_root=str(project / "main/venv/detectors"))
    cfg["scheduler"].update(python_env=str(project / "current/venv/bin/python"), astroseg_path=str(release / "astroseg"))
    (target / "config.yaml").write_text(yaml.safe_dump(cfg))
    db.commit()
    assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    assert not db.execute("PRAGMA foreign_key_check").fetchall()
    db.close()
    database.chmod(0o660)
    backup.chmod(0o660)
    print(f"Migrated {len(cells)} cell folders, verified SQLite integrity. Backup: {backup}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("project", "target", "sources", "release"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    os.umask(0o007)
    migrate(*(getattr(args, name).absolute() for name in ("project", "target", "sources", "release")))

