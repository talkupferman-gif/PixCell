from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from annotator_platform.config import get_settings


GRADE_MEANINGS = {
    5: "trusted_complete",
    4: "usable_outline",
    3: "presence_only",
    2: "ignore",
    1: "rejected_negative",
    0: "ungraded",
}


def _ensure_astroseg_on_path() -> None:
    settings = get_settings()
    pkg = Path(settings.astroseg.package_path)
    src = pkg / "src"
    if src.is_dir() and str(src) not in sys.path:
        sys.path.insert(0, str(src))


def export_snapshot_to_astroseg(
    snapshot_dir: Path,
    output_zarr: Path,
    shape_zyx: tuple[int, int, int],
    plane_id_to_index: dict[str, int],
    provenance: dict[str, Any] | None = None,
) -> Path:
    """
    Convert an immutable app snapshot into AstroSeg write_annotations Zarr.

    Grades / negatives / review state are written into cell attrs and a sidecar
    grades.json so volume training can consume the extended schema.
    """
    _ensure_astroseg_on_path()
    import zarr

    meta = json.loads((snapshot_dir / "snapshot.json").read_text(encoding="utf-8"))
    z, h, w = shape_zyx
    output_zarr.parent.mkdir(parents=True, exist_ok=True)
    root = zarr.open_group(str(output_zarr), mode="w-")
    root.attrs.update(
        schema_version=1,
        frame="reference",
        shape_zyx=list(shape_zyx),
        complete=False,
        provenance={**(provenance or {}), "snapshot": str(snapshot_dir.resolve())},
        grade_policy_version=1,
    )
    valid = root.create_dataset(
        "valid", shape=shape_zyx, chunks=(1, 256, 256), dtype="bool", fill_value=False
    )
    uncertain = root.create_dataset(
        "uncertain",
        shape=shape_zyx,
        chunks=(1, 256, 256),
        dtype="bool",
        fill_value=False,
    )

    # Coverage → valid / uncertain
    for cov in meta.get("coverage", []):
        zi = plane_id_to_index.get(cov["plane_id"]) if cov.get("plane_id") else None
        x0, y0 = int(cov["x"]), int(cov["y"])
        x1, y1 = x0 + int(cov["width"]), y0 + int(cov["height"])
        x0, y0 = max(0, x0), max(0, y0)
        x1, y1 = min(w, x1), min(h, y1)
        if cov["kind"] == "uncertain":
            if zi is None:
                uncertain[:, y0:y1, x0:x1] = True
            else:
                uncertain[zi, y0:y1, x0:x1] = True
        elif cov["kind"] in {"fully_annotated", "background"}:
            if zi is None:
                valid[:, y0:y1, x0:x1] = True
            else:
                valid[zi, y0:y1, x0:x1] = True

    cells_out = []
    grade_sidecar = []
    masks_dir = snapshot_dir / "masks"

    for cell in meta["cells"]:
        grade = int(cell.get("grade", 0))
        # Assemble sparse bbox volume across planes
        plane_masks = []
        for p in cell["planes"]:
            zi = plane_id_to_index.get(p["plane_id"])
            if zi is None:
                continue
            mask = np.load(masks_dir / p["mask"], allow_pickle=False) > 0
            plane_masks.append(
                (zi, p["x"], p["y"], mask, p.get("soma"), p.get("provenance"))
            )

        if not plane_masks:
            continue

        zs = [t[0] for t in plane_masks]
        # Global bbox in reference frame, clipped to export shape
        ys0 = min(t[2] for t in plane_masks)
        xs0 = min(t[1] for t in plane_masks)
        ys1 = max(t[2] + t[3].shape[0] for t in plane_masks)
        xs1 = max(t[1] + t[3].shape[1] for t in plane_masks)
        z0, z1 = min(zs), max(zs) + 1
        # Clip
        xs0c, ys0c = max(0, xs0), max(0, ys0)
        xs1c, ys1c = min(w, xs1), min(h, ys1)
        if xs1c <= xs0c or ys1c <= ys0c:
            continue

        local = np.zeros((z1 - z0, ys1c - ys0c, xs1c - xs0c), dtype=bool)
        soma_vol = np.zeros_like(local)
        soma_known = cell.get("soma_status") == "known_present"
        soma_absent = cell.get("soma_status") == "known_absent"

        for zi, x, y, mask, soma_rel, _prov in plane_masks:
            # Place into local volume
            lz = zi - z0
            # Overlap with clipped bbox
            src_y0 = max(0, ys0c - y)
            src_x0 = max(0, xs0c - x)
            dst_y0 = max(0, y - ys0c)
            dst_x0 = max(0, x - xs0c)
            mh, mw = mask.shape
            src_y1 = min(mh, ys1c - y)
            src_x1 = min(mw, xs1c - x)
            if src_y1 <= src_y0 or src_x1 <= src_x0:
                continue
            patch = mask[src_y0:src_y1, src_x0:src_x1]
            local[
                lz,
                dst_y0 : dst_y0 + patch.shape[0],
                dst_x0 : dst_x0 + patch.shape[1],
            ] |= patch
            if soma_rel and (masks_dir / soma_rel).is_file():
                sm = np.load(masks_dir / soma_rel, allow_pickle=False) > 0
                sp = sm[src_y0:src_y1, src_x0:src_x1]
                soma_vol[
                    lz,
                    dst_y0 : dst_y0 + sp.shape[0],
                    dst_x0 : dst_x0 + sp.shape[1],
                ] |= sp
                soma_known = True

        if not local.any() and grade != 1:
            continue

        # Mark union as needing valid coverage if not set
        for zi, x, y, mask, _, _ in plane_masks:
            yy0, xx0 = max(0, y), max(0, x)
            yy1 = min(h, y + mask.shape[0])
            xx1 = min(w, x + mask.shape[1])
            if grade in {4, 5} and yy1 > yy0 and xx1 > xx0:
                # Only actual trusted foreground is supervised without explicit coverage.
                patch = mask[yy0 - y : yy1 - y, xx0 - x : xx1 - x]
                valid[zi, yy0:yy1, xx0:xx1] |= patch

        soma_arg = None
        if soma_absent:
            soma_arg = np.zeros_like(local)
        elif soma_known:
            soma_arg = soma_vol

        cells_out.append(
            {
                "cell_id": cell["stable_id"],
                "bbox_zyx": [z0, ys0c, xs0c],
                "mask": local,
                "soma": soma_arg,
                "truncated": bool(cell.get("truncated", False)),
                # Extended attrs consumed by grade-aware AstroSeg loss
                "grade": grade,
                "review_status": cell.get("review_status", "unreviewed"),
                "origin": cell.get("origin", "human"),
            }
        )
        grade_sidecar.append(
            {
                "cell_id": cell["stable_id"],
                "grade": grade,
                "policy": GRADE_MEANINGS.get(grade, "unknown"),
                "included_as_positive": grade in {3, 4, 5},
                "included_as_negative": grade == 1,
            }
        )

    groups = root.create_group("cells")
    for index, cell in enumerate(cells_out):
        group = groups.create_group(str(index))
        group.attrs.update({k: v for k, v in cell.items() if k not in {"mask", "soma"}})
        group.attrs["soma_known"] = cell["soma"] is not None
        chunks = tuple(min(a, b) for a, b in zip(cell["mask"].shape, (1, 256, 256)))
        group.create_dataset("mask", data=cell["mask"], chunks=chunks)
        if cell["soma"] is not None:
            group.create_dataset("soma", data=cell["soma"], chunks=chunks)
    root.attrs["requires_grade_aware_training"] = any(
        c["grade"] != 5 for c in cells_out
    )
    (output_zarr.parent / (output_zarr.name + ".grades.json")).write_text(
        json.dumps(
            {"schema_version": 1, "cells": grade_sidecar, "meanings": GRADE_MEANINGS},
            indent=2,
        )
    )
    root.attrs["complete"] = True
    return output_zarr
