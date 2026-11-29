#!/usr/bin/env python
"""Re-crop exported Model-2 cell folders to tight bbox + pad; remap any masks."""

from __future__ import annotations

import argparse
import os
import sys


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-id", default=None)
    parser.add_argument("--crop-size", type=int, default=256)
    parser.add_argument("--pad", type=int, default=255)
    parser.add_argument("--force", action="store_true", help="Re-crop even if already schema v2")
    args = parser.parse_args()

    # Ensure package import when run from release tree.
    root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    sys.path.insert(0, os.path.join(root, "backend"))

    import annotator_platform.db.session as db_session
    from annotator_platform.db.simple_flow import CellSet
    from annotator_platform.services.cell_export import (
        refresh_all_exported_cell_sets,
        refresh_existing_cell_set,
    )
    from sqlalchemy import select

    db_session.init_db()
    SessionLocal = db_session.SessionLocal
    assert SessionLocal is not None
    with SessionLocal() as db:
        if args.force:
            query = select(CellSet).where(CellSet.source == "export")
            if args.project_id:
                query = query.where(CellSet.project_id == args.project_id)
            rows = list(db.scalars(query).all())
            ok = failed = 0
            for cell in rows:
                try:
                    refresh_existing_cell_set(
                        db, cell, crop_size=args.crop_size, pad=args.pad
                    )
                    ok += 1
                    print(f"updated {cell.id} {cell.path}")
                except Exception as exc:
                    failed += 1
                    print(f"FAILED {cell.id}: {exc}")
            print(f"done updated={ok} failed={failed} total={len(rows)}")
        else:
            stats = refresh_all_exported_cell_sets(
                db,
                project_id=args.project_id,
                crop_size=args.crop_size,
                pad=args.pad,
            )
            print(stats)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
