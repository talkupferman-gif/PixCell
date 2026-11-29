"""Disk-backed fragment identities and conservative, calibrated association."""

from __future__ import annotations

from contextlib import contextmanager
import csv
import json
from pathlib import Path
import sqlite3

import numpy as np
from scipy import ndimage as ndi

from .volume_io import atomic_json, zarr_module


@contextmanager
def output_lock(path):
    """OS lock releases on crashes; multiple workers may not mutate one output."""
    handle = (Path(path) / "writer.lock").open("a+b")
    try:
        if __import__("os").name == "nt":
            import msvcrt

            handle.seek(0)
            handle.write(b"0")
            handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        handle.close()


def database(output):
    db = sqlite3.connect(str(Path(output) / "fragments.sqlite"))
    db.row_factory = sqlite3.Row
    db.executescript("""
    CREATE TABLE IF NOT EXISTS units (key TEXT PRIMARY KEY);
    CREATE TABLE IF NOT EXISTS fragments (
      id INTEGER PRIMARY KEY, plane INTEGER NOT NULL, x INTEGER, y INTEGER,
      w INTEGER, h INTEGER, unit TEXT, query INTEGER, embedding TEXT,
      confidence REAL, parent INTEGER, reconciled INTEGER DEFAULT 0);
    CREATE INDEX IF NOT EXISTS spatial ON fragments(plane,x,y);
    CREATE INDEX IF NOT EXISTS parents ON fragments(parent);
    CREATE TABLE IF NOT EXISTS edges (
      a INTEGER, b INTEGER, score REAL, spatial REAL, cosine REAL,
      accepted INTEGER, reason TEXT, PRIMARY KEY(a,b));
    """)
    return db


def root_id(db, node):
    while True:
        row = db.execute(
            "SELECT parent FROM fragments WHERE id=?", (int(node),)
        ).fetchone()
        if row is None:
            raise ValueError("Invalid fragment identity database")
        if row["parent"] == node:
            return int(node)
        node = row["parent"]


def join(db, a, b):
    a, b = root_id(db, a), root_id(db, b)
    if a != b:
        db.execute("UPDATE fragments SET parent=? WHERE id=?", (min(a, b), max(a, b)))


def fragment_group(output, row):
    return zarr_module().open_group(
        str(Path(output) / "units" / row["unit"]), mode="r"
    )[str(row["query"])]


def pair_features(output, a, b, spacing, radius_um=0.0):
    """Only local mask evidence; never a nearest-soma attachment rule."""
    radius_x, radius_y = np.ceil(radius_um / np.asarray(spacing)).astype(int)
    if max(radius_x, radius_y) > 64:
        raise ValueError(
            "Link search exceeds 64 native pixels; inspect calibration/spacing"
        )
    x0, y0 = max(a["x"], b["x"] - radius_x), max(a["y"], b["y"] - radius_y)
    x1, y1 = (
        min(a["x"] + a["w"], b["x"] + b["w"] + radius_x),
        min(a["y"] + a["h"], b["y"] + b["h"] + radius_y),
    )
    cosine = float(
        np.clip(np.dot(json.loads(a["embedding"]), json.loads(b["embedding"])), -1, 1)
    )
    if x1 <= x0 or y1 <= y0:
        return {"score": 0.0, "spatial": 0.0, "cosine": cosine}
    # All fragments are bounded by the inference patch size.
    ma = np.asarray(fragment_group(output, a)["mask"])
    mb = np.asarray(fragment_group(output, b)["mask"])
    left, top = min(a["x"], b["x"]) - radius_x, min(a["y"], b["y"]) - radius_y
    right, bottom = (
        max(a["x"] + a["w"], b["x"] + b["w"]) + radius_x,
        max(a["y"] + a["h"], b["y"] + b["h"]) + radius_y,
    )
    aa, bb = (
        np.zeros((bottom - top, right - left), bool),
        np.zeros((bottom - top, right - left), bool),
    )
    aa[a["y"] - top : a["y"] - top + a["h"], a["x"] - left : a["x"] - left + a["w"]] = (
        ma
    )
    bb[b["y"] - top : b["y"] - top + b["h"], b["x"] - left : b["x"] - left + b["w"]] = (
        mb
    )
    if a["plane"] == b["plane"]:
        # Compare duplicate tiles only inside their common field of view.
        units = [
            zarr_module().open_group(
                str(Path(output) / "units" / row["unit"]), mode="r"
            )
            for row in (a, b)
        ]
        origins = [unit.attrs["origin_zyx"] for unit in units]
        cx0, cy0 = max(o[2] for o in origins), max(o[1] for o in origins)
        cx1 = min(o[2] + unit["valid"].shape[1] for o, unit in zip(origins, units))
        cy1 = min(o[1] + unit["valid"].shape[0] for o, unit in zip(origins, units))
        yy, xx = np.ogrid[top:bottom, left:right]
        common = (yy >= cy0) & (yy < cy1) & (xx >= cx0) & (xx < cx1)
        aa &= common
        bb &= common
    if radius_um > 0:
        gy, gx = np.ogrid[-radius_y : radius_y + 1, -radius_x : radius_x + 1]
        structure = (gy * spacing[1]) ** 2 + (
            gx * spacing[0]
        ) ** 2 <= radius_um**2 + 1e-9
        overlap_a = (aa & ndi.binary_dilation(bb, structure=structure)).sum() / max(
            1, aa.sum()
        )
        overlap_b = (bb & ndi.binary_dilation(aa, structure=structure)).sum() / max(
            1, bb.sum()
        )
    else:
        intersection = (aa & bb).sum()
        overlap_a, overlap_b = (
            intersection / max(1, aa.sum()),
            intersection / max(1, bb.sum()),
        )
    # min prevents a small crossing fragment from swallowing a whole neighboring cell.
    # At tile borders, incomplete fragments stay unresolved rather than guessed.
    spatial = float(min(overlap_a, overlap_b))
    return {
        "score": 0.5 * spatial + 0.5 * ((cosine + 1) / 2),
        "spatial": spatial,
        "cosine": cosine,
    }


def reconcile(output, stack, calibration=None, search_radius_um=2.0):
    """Resume in ID order; every accepted identity edge retains its evidence."""
    db = database(output)
    spacing = stack.data["pixel_size_um"]
    radius = (
        float(calibration["max_link_distance_um"]) if calibration else search_radius_um
    )
    margin = float(calibration.get("margin", 0.1)) if calibration else 0.1
    if (
        not np.isfinite(radius)
        or radius < 0
        or max(np.ceil(radius / np.asarray(spacing))) > 64
    ):
        raise ValueError("Invalid or excessive link search radius")
    pad_x, pad_y = np.ceil(radius / np.asarray(spacing)).astype(int)
    try:
        cursor = db.execute("SELECT * FROM fragments WHERE reconciled=0 ORDER BY id")
        for a in cursor:
            candidates = []
            near = db.execute(
                """SELECT * FROM fragments WHERE id<? AND plane>=? AND plane<=?
                AND x<? AND x+w>? AND y<? AND y+h>?""",
                (
                    a["id"],
                    a["plane"] - 1,
                    a["plane"],
                    a["x"] + a["w"] + int(pad_x),
                    a["x"] - int(pad_x),
                    a["y"] + a["h"] + int(pad_y),
                    a["y"] - int(pad_y),
                ),
            )
            for b in near:
                if a["plane"] == b["plane"] and a["unit"] == b["unit"]:
                    continue  # separate queries within one prediction are competing cells
                gap = abs(float(stack.z[a["plane"]] - stack.z[b["plane"]]))
                if (
                    a["plane"] != b["plane"]
                    and calibration
                    and gap > calibration["max_z_gap_um"]
                ):
                    continue
                features = pair_features(
                    output, a, b, spacing, radius if a["plane"] != b["plane"] else 0.0
                )
                if features["spatial"] > 0:
                    candidates.append((b, features, root_id(db, b["id"])))
            # Compare distinct identities, not duplicate tiles of the same identity.
            best_by_root = {}
            for item in candidates:
                if (
                    item[2] not in best_by_root
                    or item[1]["score"] > best_by_root[item[2]][1]["score"]
                ):
                    best_by_root[item[2]] = item
            ranked = sorted(
                best_by_root.values(),
                key=lambda item: (-item[1]["score"], item[0]["id"]),
            )
            accepted = None
            conflict = False
            if calibration and ranked:
                best_score = ranked[0][1]["score"]
                second = ranked[1][1]["score"] if len(ranked) > 1 else 0.0
                if (
                    best_score >= calibration["threshold"]
                    and best_score - second >= margin
                ):
                    accepted = ranked[0][0]["id"]
                    destination = root_id(db, accepted)
                    # Different queries in one tile must not collapse through a
                    # transitive link via a previously reconstructed plane.
                    for other in db.execute(
                        "SELECT id FROM fragments WHERE unit=? AND id<?",
                        (a["unit"], a["id"]),
                    ):
                        if root_id(db, other["id"]) == destination:
                            conflict = True
                            accepted = None
                            break
            for b, features, _ in candidates:
                accept = b["id"] == accepted
                reason = (
                    "calibrated"
                    if accept
                    else (
                        "uncalibrated"
                        if not calibration
                        else "competing_query"
                        if conflict
                        else "low_score_or_ambiguous"
                    )
                )
                db.execute(
                    "INSERT OR REPLACE INTO edges VALUES(?,?,?,?,?,?,?)",
                    (
                        a["id"],
                        b["id"],
                        features["score"],
                        features["spatial"],
                        features["cosine"],
                        int(accept),
                        reason,
                    ),
                )
                if accept:
                    join(db, a["id"], b["id"])
            db.execute("UPDATE fragments SET reconciled=1 WHERE id=?", (a["id"],))
            db.commit()
        # Flatten parent pointers using constant memory for indexed export queries.
        for row in db.execute("SELECT id FROM fragments ORDER BY id"):
            db.execute(
                "UPDATE fragments SET parent=? WHERE id=?",
                (root_id(db, row["id"]), row["id"]),
            )
        db.commit()
        with (Path(output) / "links.csv").open(
            "w", newline="", encoding="utf-8"
        ) as handle:
            writer = csv.writer(handle)
            writer.writerow(
                [
                    "fragment_a",
                    "fragment_b",
                    "score",
                    "spatial",
                    "cosine",
                    "accepted",
                    "reason",
                ]
            )
            for row in db.execute("SELECT * FROM edges ORDER BY a,b"):
                writer.writerow(tuple(row))
    finally:
        db.close()


def export_cells(output, stack, max_morphology_voxels=32_000_000):
    from .volume_morphology import morphology

    output = Path(output)
    db = database(output)
    annotations = zarr_module().open_group(str(output / "cells.zarr"), mode="w")
    annotations.attrs.update(
        schema_version=1,
        stack_id=stack.data["stack_id"],
        donor_id=stack.data["donor_id"],
        specimen_id=stack.data["specimen_id"],
        frame="reference",
        shape_zyx=list(stack.shape),
        z_um=stack.z.tolist(),
        pixel_size_um=stack.data["pixel_size_um"],
        depth_mode=stack.data["depth_mode"],
        stack_fingerprint=stack.fingerprint(),
        complete=False,
        provenance={
            "manifest": str(stack.path),
            "planes": stack.data["planes"],
            "depth_review": stack.data.get("depth_review"),
        },
    )
    cells = annotations.create_group("cells")
    annotations.create_dataset(
        "valid", shape=stack.shape, chunks=(1, 256, 256), dtype="bool", fill_value=False
    )
    annotations.create_dataset(
        "uncertain",
        shape=stack.shape,
        chunks=(1, 256, 256),
        dtype="bool",
        fill_value=False,
    )
    # Preserve acquisition/prediction validity without loading a complete plane.
    for row in db.execute("SELECT key FROM units ORDER BY key"):
        unit = zarr_module().open_group(str(output / "units" / row["key"]), mode="r")
        z, y, x = unit.attrs["origin_zyx"]
        valid = np.asarray(unit["valid"])
        height, width = (
            min(valid.shape[0], stack.shape[1] - y),
            min(valid.shape[1], stack.shape[2] - x),
        )
        if height > 0 and width > 0:
            dest = annotations["valid"]
            dest[z, y : y + height, x : x + width] |= valid[:height, :width]
    count = 0
    import json

    progress = json.loads((output / "progress.json").read_text(encoding="utf-8"))
    uncalibrated = progress["settings"]["calibration"] is None
    with (output / "morphology.csv").open("w", newline="", encoding="utf-8") as table:
        fields = [
            "cell_id",
            "confidence",
            "truncated",
            "uncertain",
            "mask_voxels",
            "soma_volume_um3",
            "process_length_um",
            "branch_points",
            "components",
            "sholl_json",
            "measurement_status",
        ]
        writer = csv.DictWriter(table, fieldnames=fields)
        writer.writeheader()
        for row in db.execute("SELECT DISTINCT parent FROM fragments ORDER BY parent"):
            identity = row["parent"]
            bounds = db.execute(
                "SELECT min(plane),max(plane),min(y),max(y+h),min(x),max(x+w),avg(confidence) FROM fragments WHERE parent=?",
                (identity,),
            ).fetchone()
            z0, z1, y0, y1, x0, x1, confidence = bounds
            shape = (z1 - z0 + 1, y1 - y0, x1 - x0)
            target = cells.create_group(str(count))
            cell_id = f"cell_{identity:08d}"
            truncated = (
                z0 == 0
                or z1 == stack.shape[0] - 1
                or x0 == 0
                or y0 == 0
                or x1 == stack.shape[2]
                or y1 == stack.shape[1]
                or (z0 > 0 and stack.data["planes"][z0 - 1]["path"] is None)
                or (
                    z1 + 1 < stack.shape[0]
                    and stack.data["planes"][z1 + 1]["path"] is None
                )
            )
            uncertain = (
                uncalibrated
                or db.execute(
                    "SELECT 1 FROM edges e JOIN fragments f ON f.id=e.a JOIN fragments g ON g.id=e.b WHERE e.accepted=0 AND f.parent!=g.parent AND (f.parent=? OR g.parent=?) LIMIT 1",
                    (identity, identity),
                ).fetchone()
                is not None
            )
            target.attrs.update(
                cell_id=cell_id,
                bbox_zyx=[z0, y0, x0],
                soma_known=False,
                truncated=bool(truncated),
                uncertain=bool(uncertain),
                confidence=confidence,
            )
            chunks = (1, min(256, shape[1]), min(256, shape[2]))
            mask = target.create_dataset(
                "mask", shape=shape, chunks=chunks, dtype="bool", fill_value=False
            )
            soma = target.create_dataset(
                "soma", shape=shape, chunks=chunks, dtype="bool", fill_value=False
            )
            for fragment in db.execute(
                "SELECT * FROM fragments WHERE parent=? ORDER BY id", (identity,)
            ):
                group = fragment_group(output, fragment)
                z, y, x = fragment["plane"] - z0, fragment["y"] - y0, fragment["x"] - x0
                sy, sx = slice(y, y + fragment["h"]), slice(x, x + fragment["w"])
                mask[z, sy, sx] |= np.asarray(group["mask"])
                soma[z, sy, sx] |= np.asarray(group["soma"])
            status = "review_required" if uncertain or truncated else "supported"
            if np.prod(shape) <= max_morphology_voxels:
                full_mask, full_soma = np.asarray(mask), np.asarray(soma)
                has_soma = bool(full_soma.any())
                target.attrs["soma_known"] = has_soma
                if not has_soma:
                    status = "soma_unresolved"
                    uncertain = True
                elif ndi.label(full_soma, np.ones((3, 3, 3)))[1] > 1:
                    status = "multiple_soma_candidates"
                    uncertain = True
                measured = morphology(
                    full_mask,
                    full_soma,
                    [z0, y0, x0],
                    stack.z,
                    stack.data["pixel_size_um"],
                    stack.data["depth_mode"],
                    output / "graphs" / f"{cell_id}.json",
                )
                voxels = int(full_mask.sum())
            else:
                measured = {}
                voxels = None
                status = "oversized_measurements_deferred"
                uncertain = True
            target.attrs["uncertain"] = bool(uncertain)
            # Exported uncertainty covers predicted masks only; not a claim of human GT.
            if uncertain:
                for fragment in db.execute(
                    "SELECT * FROM fragments WHERE parent=?", (identity,)
                ):
                    z, y, x = fragment["plane"], fragment["y"], fragment["x"]
                    annotations["uncertain"][
                        z, y : y + fragment["h"], x : x + fragment["w"]
                    ] |= np.asarray(fragment_group(output, fragment)["mask"])
            writer.writerow(
                dict(
                    cell_id=cell_id,
                    confidence=confidence,
                    truncated=truncated,
                    uncertain=uncertain,
                    mask_voxels=voxels,
                    measurement_status=status,
                    **measured,
                )
            )
            count += 1
    db.close()
    annotations.attrs["complete"] = True
    atomic_json(
        output / "reconstruction.json",
        {
            "schema_version": 1,
            "stack_id": stack.data["stack_id"],
            "cells": count,
            "depth_mode": stack.data["depth_mode"],
            "links": "links.csv",
            "masks": "cells.zarr",
            "note": "Graph edges describe observed skeleton connectivity. Cross-fragment identity links are inferred and separately recorded in links.csv.",
            "human_accuracy_gate": "pending",
        },
    )
    return count
