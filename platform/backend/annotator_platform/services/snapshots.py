from __future__ import annotations

import json
import hashlib
import shutil
from datetime import datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from annotator_platform.config import get_settings
from annotator_platform.db.models import (
    Cell,
    CellPlaneMask,
    CoverageRegion,
    Snapshot,
)
from annotator_platform.services.annotations import get_revision


def _create_snapshot(
    db: Session,
    *,
    project_id: str,
    stack_id: str,
    name: str,
    notes: str,
    user_id: str,
) -> Snapshot:
    settings = get_settings()
    rev = get_revision(db, stack_id)
    import uuid

    name = Path(name).name
    dest = (
        settings.storage_root
        / "snapshots"
        / stack_id
        / uuid.uuid4().hex[:16]
    )
    dest.mkdir(parents=True, exist_ok=True)

    cells = db.scalars(
        select(Cell).where(Cell.stack_id == stack_id, Cell.deleted.is_(False))
    ).all()
    cell_payload = []
    masks_dir = dest / "masks"
    masks_dir.mkdir(exist_ok=True)
    for cell in cells:
        planes = []
        for pm in db.scalars(
            select(CellPlaneMask).where(CellPlaneMask.cell_id == cell.id)
        ).all():
            stem = hashlib.sha256(f"{cell.id}:{pm.plane_id}".encode()).hexdigest()[:16]
            rel = f"{stem}.png"
            shutil.copy2(pm.mask_path, masks_dir / rel)
            soma_rel = None
            if pm.soma_path and Path(pm.soma_path).is_file():
                soma_rel = f"{stem}_soma.png"
                shutil.copy2(pm.soma_path, masks_dir / soma_rel)
            planes.append(
                {
                    "plane_id": pm.plane_id,
                    "x": pm.x,
                    "y": pm.y,
                    "width": pm.width,
                    "height": pm.height,
                    "mask": rel,
                    "soma": soma_rel,
                    "provenance": pm.provenance,
                }
            )
        cell_payload.append(
            {
                "id": cell.id,
                "stable_id": cell.stable_id,
                "grade": cell.grade,
                "soma_status": cell.soma_status,
                "truncated": cell.truncated,
                "color": cell.color,
                "notes": cell.notes,
                "origin": cell.origin,
                "review_status": cell.review_status,
                "planes": planes,
            }
        )

    coverage = [
        {
            "id": c.id,
            "plane_id": c.plane_id,
            "kind": c.kind,
            "x": c.x,
            "y": c.y,
            "width": c.width,
            "height": c.height,
        }
        for c in db.scalars(
            select(CoverageRegion).where(CoverageRegion.stack_id == stack_id)
        ).all()
    ]

    meta = {
        "schema_version": 1,
        "stack_id": stack_id,
        "revision": rev,
        "immutable": True,
        "cells": cell_payload,
        "coverage": coverage,
        "created_at": datetime.utcnow().isoformat() + "Z",
    }
    (dest / "snapshot.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")

    snap = Snapshot(
        project_id=project_id,
        stack_id=stack_id,
        name=name,
        notes=notes,
        revision=rev,
        path=str(dest),
        immutable=True,
        created_by=user_id,
    )
    db.add(snap)
    db.commit()
    db.refresh(snap)
    return snap


def create_snapshot(db, *, stack_id, **kwargs):
    from .locking import stack_lock

    with stack_lock(stack_id):
        db.expire_all()
        return _create_snapshot(db, stack_id=stack_id, **kwargs)
