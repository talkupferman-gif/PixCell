"""Fuse overlapping fragments into sparse per-cell, per-plane native mask chunks."""

import hashlib
import json
import math
import sqlite3
from pathlib import Path

import numpy as np

from .cache import FragmentCache
from .io import atomic_json


def export_masks(
    output, chunk_size=256, threshold=0.5, *, cache_bytes=64 * 1024 * 1024
):
    if chunk_size < 16 or chunk_size > 2048 or not 0 < threshold < 1:
        raise ValueError("Invalid export chunk size/threshold")
    output = Path(output)
    cache = FragmentCache(cache_bytes)
    db = sqlite3.connect(output / "work.sqlite")
    db.execute(
        "CREATE TABLE IF NOT EXISTS chunk_inputs (cell TEXT, plane INTEGER, x INTEGER, y INTEGER, fragment TEXT, local_plane INTEGER)"
    )
    db.execute("DELETE FROM chunk_inputs")
    db.execute(
        "CREATE INDEX IF NOT EXISTS chunk_lookup ON chunk_inputs(cell,plane,x,y)"
    )
    try:
        for fid, bid, path, x, y, size, center in db.execute("SELECT * FROM fragments"):
            cell = db.execute(
                "SELECT parent FROM identities WHERE id=?", (bid,)
            ).fetchone()[0]
            f = cache.get(path)
            for local, plane in enumerate(f["plane_indices"]):
                if plane < 0 or not f["valid"][local].any():
                    continue
                for cy in range(
                    math.floor(y / chunk_size) * chunk_size, y + size, chunk_size
                ):
                    for cx in range(
                        math.floor(x / chunk_size) * chunk_size,
                        x + size,
                        chunk_size,
                    ):
                        db.execute(
                            "INSERT INTO chunk_inputs VALUES (?,?,?,?,?,?)",
                            (cell, int(plane), cx, cy, fid, local),
                        )
        db.commit()
        root = output / "masks"
        root.mkdir(exist_ok=True)
        with (output / "mask_chunks.jsonl.tmp").open("w") as index:
            for cell, plane, x, y in db.execute(
                "SELECT DISTINCT cell,plane,x,y FROM chunk_inputs ORDER BY cell,plane,y,x"
            ):
                total = np.zeros((chunk_size, chunk_size), np.float32)
                weight = np.zeros_like(total)
                soma = np.zeros_like(total)
                for fid, local in db.execute(
                    "SELECT fragment,local_plane FROM chunk_inputs WHERE cell=? AND plane=? AND x=? AND y=?",
                    (cell, plane, x, y),
                ):
                    _, _, path, fx, fy, size, _ = db.execute(
                        "SELECT * FROM fragments WHERE id=?", (fid,)
                    ).fetchone()
                    x0, y0, x1, y1 = (
                        max(x, fx),
                        max(y, fy),
                        min(x + chunk_size, fx + size),
                        min(y + chunk_size, fy + size),
                    )
                    src = np.s_[local, y0 - fy : y1 - fy, x0 - fx : x1 - fx]
                    dst = np.s_[y0 - y : y1 - y, x0 - x : x1 - x]
                    f = cache.get(path)
                    v = f["valid"][src]
                    total[dst] += f["probability"][src].astype(np.float32) * v
                    if "soma" in f:
                        soma[dst] += f["soma"][src].astype(np.float32) * v
                    weight[dst] += v
                total /= np.maximum(weight, 1)
                soma /= np.maximum(weight, 1)
                # Keep support even if the thresholded mask is empty: this differs from unobserved pixels.
                name = (
                    hashlib.sha256(f"{cell}:{plane}:{x}:{y}".encode()).hexdigest()[:32]
                    + ".npz"
                )
                np.savez_compressed(
                    root / name,
                    mask=total >= threshold,
                    probability=total.astype(np.float16),
                    soma=soma.astype(np.float16),
                    valid=weight > 0,
                )
                index.write(
                    json.dumps(
                        dict(
                            cell_id=cell,
                            plane_index=plane,
                            origin_xy=[x, y],
                            size=chunk_size,
                            path="masks/" + name,
                            reviewed=False,
                        )
                    )
                    + "\n"
                )
        (output / "mask_chunks.jsonl.tmp").replace(output / "mask_chunks.jsonl")
        atomic_json(
            output / "mask_export.json",
            dict(
                schema_version=1,
                frame="reference_level0",
                overlap_preserved=True,
                threshold=threshold,
                chunk_size=chunk_size,
                index="mask_chunks.jsonl",
                interpolated_voxels=False,
                note="One sparse mask per linked cell; overlapping probabilities are averaged on valid support. No inferred links create foreground voxels.",
            ),
        )
    finally:
        db.close()
    return output / "mask_chunks.jsonl"
