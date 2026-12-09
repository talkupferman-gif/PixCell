#!/usr/bin/env python3
"""Read-only integrity check for a PixCell six-folder data/ directory."""
import argparse
from pathlib import Path
import sqlite3
import sys


def check(data_dir: Path) -> int:
    errors: list[str] = []
    db_path = data_dir / "annotator.db"
    if not db_path.is_file():
        print(f"FAIL: missing {db_path}")
        return 1

    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        ic = conn.execute("PRAGMA integrity_check").fetchone()[0]
        if ic != "ok":
            errors.append(f"SQLite integrity_check failed: {ic}")

        tables = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }

        if "cell_sets" in tables:
            cols = {
                r[1] for r in conn.execute("PRAGMA table_info(cell_sets)").fetchall()
            }
            if "path" in cols:
                rows = conn.execute("SELECT id, path FROM cell_sets").fetchall()
                missing = 0
                legacy = 0
                for cid, raw in rows:
                    if not raw:
                        continue
                    if "runtimes/live" in raw or "/.pilot" in raw:
                        legacy += 1
                    if not Path(raw).exists():
                        missing += 1
                print(
                    f"cell_sets: total={len(rows)} missing_on_disk={missing} legacy_paths={legacy}"
                )
                if legacy:
                    errors.append(f"{legacy} cell_sets rows still contain legacy paths")
                if missing:
                    errors.append(f"{missing} cell_sets paths do not exist on disk")
    finally:
        conn.close()

    working = data_dir / "working"
    broken_links = 0
    if working.is_dir():
        for p in working.rglob("*"):
            if p.is_symlink() and not p.exists():
                broken_links += 1
    print(f"working_broken_symlinks={broken_links}")
    if broken_links:
        errors.append(f"{broken_links} broken symlinks under {working}")

    single_cells = data_dir / "longterm" / "exports" / "Single_Cell_Images"
    if not single_cells.exists():
        errors.append(f"Missing preserved export: {single_cells}")
    else:
        print(f"Single_Cell_Images: OK ({single_cells})")

    if errors:
        for err in errors:
            print(f"FAIL: {err}")
        return 1
    print("OK: data integrity checks passed")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data_dir", type=Path, help="Path to data/ or staging data/")
    args = parser.parse_args()
    return check(args.data_dir.resolve())


if __name__ == "__main__":
    sys.exit(main())
