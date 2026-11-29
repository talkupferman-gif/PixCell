"""Restartable tiled WSI detection, native triplets and conservative reconciliation."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

import numpy as np
import torch
from torch.nn import functional as F

from .cache import FragmentCache
from .io import Reader, atomic_json, crop_windows, stack_fingerprint
from .train import device_for, load_model


def digest(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def database(output, contract):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    existing = output / "run.json"
    if existing.exists() and json.loads(existing.read_text()) != contract:
        raise ValueError("Cannot resume with different inputs/checkpoints/settings")
    atomic_json(existing, contract)
    db = sqlite3.connect(output / "work.sqlite")
    db.execute("CREATE TABLE IF NOT EXISTS done (key TEXT PRIMARY KEY)")
    db.execute(
        "CREATE TABLE IF NOT EXISTS boxes (id TEXT PRIMARY KEY, plane INTEGER, x REAL, y REAL, x0 REAL, y0 REAL, x1 REAL, y1 REAL, score REAL)"
    )
    db.execute("CREATE INDEX IF NOT EXISTS boxes_spatial ON boxes(plane,x,y)")
    db.execute(
        "CREATE TABLE IF NOT EXISTS fragments (id TEXT PRIMARY KEY, box_id TEXT, path TEXT, x0 INTEGER, y0 INTEGER, size INTEGER, center INTEGER)"
    )
    db.execute("CREATE INDEX IF NOT EXISTS fragment_box ON fragments(box_id)")
    db.commit()
    return db


def decode(out, threshold=0.3):
    scores = out["center_logits"].sigmoid()[0, 0]
    peaks = (scores == F.max_pool2d(scores[None, None], 3, 1, 1)[0, 0]) & (
        scores >= threshold
    )
    y, x = peaks.nonzero(as_tuple=True)
    points = (torch.stack([x, y], 1) + out["offsets"][0, :, y, x].T) * 4
    extents = out["extents"][0, :, y, x].T * 4
    boxes = torch.cat([points - extents[:, :2], points + extents[:, 2:]], 1)
    # One device-to-host transfer, rather than several synchronizations per cell.
    rows = torch.cat([points, boxes, scores[y, x, None]], 1).detach().cpu().tolist()
    for row in rows:
        yield dict(target_xy=row[:2], xyxy=row[2:6], score=row[6])


def detect(
    checkpoint,
    manifest,
    output,
    *,
    threshold=0.3,
    halo=None,
    device="auto",
    plane_indices=None,
    save_crops=True,
):
    device = device_for(device)
    model, cfg, _ = load_model(checkpoint, device, "detector")
    halo = min(64, cfg.size // 4) if halo is None else halo
    if halo < 0 or 2 * halo >= cfg.size or not 0 < threshold < 1:
        raise ValueError("Invalid detector threshold/halo")
    contract = dict(
        stage="detect",
        schema_version=1,
        source=stack_fingerprint(manifest),
        checkpoint=digest(checkpoint),
        threshold=threshold,
        halo=halo,
        planes=plane_indices,
        save_crops=save_crops,
    )
    db = database(output, contract)
    count = 0
    try:
        with Reader(manifest) as reader, torch.inference_mode():
            width, height = reader.data["dimensions_xy"]
            core = (cfg.size - 2 * halo) * cfg.detector_scale
            for zi in (
                plane_indices
                if plane_indices is not None
                else range(len(reader.data["planes"]))
            ):
                if not 0 <= zi < len(reader.data["planes"]):
                    raise ValueError("Invalid requested plane")
                if reader.data["planes"][zi].get("path") is None:
                    continue
                for cy in range(0, height, core):
                    for cx in range(0, width, core):
                        key = f"{zi}:{cx}:{cy}"
                        if db.execute(
                            "SELECT 1 FROM done WHERE key=?", (key,)
                        ).fetchone():
                            continue
                        x, y = (
                            cx - halo * cfg.detector_scale,
                            cy - halo * cfg.detector_scale,
                        )
                        rgb, valid = reader.read(
                            zi,
                            x,
                            y,
                            cfg.size,
                            scale=cfg.detector_scale,
                            background=cfg.signal_max,
                        )
                        image = torch.from_numpy(
                            rgb.transpose(2, 0, 1) / cfg.signal_max
                        )[None].to(device)
                        for j, box in enumerate(decode(model(image), threshold)):
                            point = np.array(box["target_xy"]) * cfg.detector_scale + [
                                x,
                                y,
                            ]
                            if not (
                                cx <= point[0] < min(cx + core, width)
                                and cy <= point[1] < min(cy + core, height)
                            ):
                                continue
                            px, py = np.floor(box["target_xy"]).astype(int)
                            if not (
                                0 <= px < cfg.size
                                and 0 <= py < cfg.size
                                and valid[py, px]
                            ):
                                continue
                            bounds = np.array(box["xyxy"]) * cfg.detector_scale + [
                                x,
                                y,
                                x,
                                y,
                            ]
                            bid = hashlib.sha256(f"{key}:{j}".encode()).hexdigest()[:24]
                            db.execute(
                                "INSERT OR REPLACE INTO boxes VALUES (?,?,?,?,?,?,?,?,?)",
                                (
                                    bid,
                                    zi,
                                    *point.tolist(),
                                    *bounds.tolist(),
                                    box["score"],
                                ),
                            )
                        db.execute("INSERT INTO done VALUES (?)", (key,))
                        db.commit()
                        count += 1
                        if count % 20 == 0:
                            print(f"Detection: {count} new tiles complete", flush=True)
        # Streaming export: rows remain on disk even for a giant slide.
        with (Path(output) / "boxes.jsonl.tmp").open("w", encoding="utf-8") as f:
            for row in db.execute("SELECT * FROM boxes ORDER BY plane,y,x,id"):
                f.write(
                    json.dumps(
                        dict(
                            id=row[0],
                            plane_index=row[1],
                            target_xy=list(row[2:4]),
                            xyxy=list(row[4:8]),
                            score=row[8],
                        )
                    )
                    + "\n"
                )
        (Path(output) / "boxes.jsonl.tmp").replace(Path(output) / "boxes.jsonl")
    finally:
        db.close()
    if save_crops:
        extract_crops(
            manifest,
            Path(output) / "boxes.jsonl",
            Path(output) / "cell_images",
            size=cfg.size,
            depth=1,
            overlap=cfg.overlap,
            margin=cfg.margin,
            background=cfg.signal_max,
        )
    return Path(output) / "boxes.jsonl"


def extract_crops(
    manifest,
    boxes_jsonl,
    output,
    *,
    size=512,
    depth=3,
    overlap=64,
    margin=16,
    background=255.0,
):
    """Extract training/annotation images without requiring a segmentation model."""
    import tifffile

    output = Path(output)
    db = database(
        output,
        dict(
            stage="extract",
            schema_version=1,
            source=stack_fingerprint(manifest),
            boxes=digest(boxes_jsonl),
            size=size,
            depth=depth,
            overlap=overlap,
            margin=margin,
            background=background,
        ),
    )
    try:
        with (
            Reader(manifest, aligned=depth > 1) as reader,
            Path(boxes_jsonl).open() as f,
            (output / "crops.jsonl.tmp").open("w") as index,
        ):
            for line in f:
                box = json.loads(line)
                center = int(box["plane_index"])
                if not 0 <= center < len(reader.data["planes"]) or not reader.data[
                    "planes"
                ][center].get("path"):
                    raise ValueError("Crop target refers to a missing/invalid plane")
                for window in crop_windows(box["xyxy"], size, overlap, margin):
                    fid = hashlib.sha256(
                        f"{box['id']}:{window['crop_index']}".encode()
                    ).hexdigest()[:24]
                    record = dict(
                        id=fid,
                        detection_id=box["id"],
                        target_xy=box["target_xy"],
                        center_plane=center,
                        image=fid + ".tif",
                        validity=fid + ".npz",
                        **window,
                        pixel_size_um=reader.data.get("pixel_size_um"),
                        depth_mode=reader.data.get("depth_mode", "unverified"),
                    )
                    if not db.execute(
                        "SELECT 1 FROM done WHERE key=?", (fid,)
                    ).fetchone():
                        slab = reader.triplet(
                            center, window, size, background=background, depth=depth
                        )
                        record.update(
                            plane_indices=slab["plane_indices"],
                            z_relative=slab["z_relative"].tolist(),
                            z_known=slab["z_known"],
                        )
                        tifffile.imwrite(
                            output / record["image"],
                            slab["image"],
                            photometric="rgb",
                            metadata={"axes": "ZYXS"},
                        )
                        np.savez_compressed(
                            output / record["validity"], valid=slab["valid"]
                        )
                        atomic_json(output / (fid + ".json"), record)
                        db.execute("INSERT INTO done VALUES (?)", (fid,))
                        db.commit()
                    else:
                        record = json.loads((output / (fid + ".json")).read_text())
                    index.write(json.dumps(record) + "\n")
        (output / "crops.jsonl.tmp").replace(output / "crops.jsonl")
    finally:
        db.close()
    return output / "crops.jsonl"


def segment_boxes(
    checkpoint, manifest, boxes_jsonl, output, *, device="auto", save_images=True
):
    device = device_for(device)
    model, cfg, _ = load_model(checkpoint, device, "segmenter")
    contract = dict(
        stage="segment",
        schema_version=1,
        source=stack_fingerprint(manifest),
        checkpoint=digest(checkpoint),
        boxes=digest(boxes_jsonl),
        save_images=save_images,
    )
    db = database(output, contract)
    output = Path(output)
    (output / "fragments").mkdir(exist_ok=True)
    (output / "crops").mkdir(exist_ok=True)
    try:
        with (
            Reader(manifest, aligned=True) as reader,
            Path(boxes_jsonl).open() as lines,
            torch.inference_mode(),
        ):
            for line in lines:
                box = json.loads(line)
                bid = str(box["id"])
                center = int(box["plane_index"])
                if not 0 <= center < len(reader.data["planes"]) or not reader.data[
                    "planes"
                ][center].get("path"):
                    raise ValueError("Detection center refers to missing/invalid plane")
                if not np.isfinite(box["target_xy"]).all():
                    raise ValueError("Invalid target coordinates")
                db.execute(
                    "INSERT OR REPLACE INTO boxes VALUES (?,?,?,?,?,?,?,?,?)",
                    (
                        bid,
                        center,
                        *box["target_xy"],
                        *box["xyxy"],
                        box.get("score", 1.0),
                    ),
                )
                for window in crop_windows(
                    box["xyxy"], cfg.size, cfg.overlap, cfg.margin
                ):
                    fid = hashlib.sha256(
                        f"{bid}:{window['crop_index']}".encode()
                    ).hexdigest()[:24]
                    if db.execute("SELECT 1 FROM done WHERE key=?", (fid,)).fetchone():
                        continue
                    slab = reader.triplet(
                        center,
                        window,
                        cfg.size,
                        background=cfg.signal_max,
                        depth=cfg.depth,
                    )
                    target = np.asarray(box["target_xy"]) - window["origin_xy"]
                    batch = dict(
                        image=torch.from_numpy(
                            slab["image"].transpose(0, 3, 1, 2) / cfg.signal_max
                        )[None].to(device),
                        valid=torch.from_numpy(slab["valid"])[None].to(device),
                        target_xy=torch.tensor(
                            target, dtype=torch.float32, device=device
                        )[None],
                        z_relative=torch.from_numpy(slab["z_relative"])[None].to(
                            device
                        ),
                        z_known=torch.tensor([slab["z_known"]], device=device),
                    )
                    pred = model(**batch)
                    probability = (
                        pred["mask_logits"].sigmoid()[0].cpu().numpy() * slab["valid"]
                    )
                    soma = (
                        pred["soma_logits"].sigmoid()[0].cpu().numpy() * slab["valid"]
                    )
                    path = output / "fragments" / f"{fid}.npz"
                    np.savez_compressed(
                        path,
                        probability=probability.astype(np.float16),
                        soma=soma.astype(np.float16),
                        valid=slab["valid"],
                        plane_indices=np.array(
                            [-1 if z is None else z for z in slab["plane_indices"]]
                        ),
                    )
                    metadata = dict(
                        id=fid,
                        detection_id=bid,
                        target_xy=box["target_xy"],
                        center_plane=center,
                        **window,
                        plane_indices=slab["plane_indices"],
                        pixel_size_um=reader.data.get("pixel_size_um"),
                        z_um=[p.get("z_um") for p in reader.data["planes"]],
                        depth_mode=reader.data.get("depth_mode", "unverified"),
                        touches_xy_boundary=bool(
                            (probability[:, 0, :] > 0.5).any()
                            or (probability[:, -1, :] > 0.5).any()
                            or (probability[:, :, 0] > 0.5).any()
                            or (probability[:, :, -1] > 0.5).any()
                        ),
                        native_resolution=True,
                        reviewed=False,
                    )
                    from scipy.ndimage import binary_erosion

                    boundary = np.stack([v & ~binary_erosion(v) for v in slab["valid"]])
                    metadata["touches_source_boundary"] = bool(
                        ((probability > 0.5) & boundary).any()
                    )
                    metadata["missing_neighbor"] = any(
                        i is None or not slab["valid"][k].any()
                        for k, i in enumerate(slab["plane_indices"])
                    )
                    atomic_json(path.with_suffix(".json"), metadata)
                    if save_images:
                        import tifffile

                        # Float TIFF preserves quantitative source values; preview tools may map display range.
                        tifffile.imwrite(
                            output / "crops" / f"{fid}.tif",
                            slab["image"],
                            photometric="rgb",
                            metadata={"axes": "ZYXS"},
                        )
                    db.execute(
                        "INSERT OR REPLACE INTO fragments VALUES (?,?,?,?,?,?,?)",
                        (
                            fid,
                            bid,
                            str(path.resolve()),
                            *window["origin_xy"],
                            cfg.size,
                            center,
                        ),
                    )
                    db.execute("INSERT INTO done VALUES (?)", (fid,))
                    db.commit()
    finally:
        db.close()
    return output


def _agreement(db, left, right, threshold, cache=None):
    """Fuse each side before scoring: overlapping crops are not new evidence."""
    cache = cache if cache is not None else FragmentCache()
    size = 256
    db.execute(
        "CREATE TEMP TABLE IF NOT EXISTS agreement_inputs (side INTEGER,x INTEGER,y INTEGER,plane INTEGER,fragment TEXT,local_plane INTEGER)"
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS agreement_tile ON agreement_inputs(x,y,plane)"
    )
    db.execute("DELETE FROM agreement_inputs")
    for side, bid in enumerate((left, right)):
        for row in db.execute("SELECT * FROM fragments WHERE box_id=?", (bid,)):
            fid, _, path, fx, fy, extent, _ = row
            arrays = cache.get(path)
            for local, plane in enumerate(arrays["plane_indices"]):
                if plane < 0 or not arrays["valid"][local].any():
                    continue
                db.executemany(
                    "INSERT INTO agreement_inputs VALUES (?,?,?,?,?,?)",
                    (
                        (side, x, y, int(plane), fid, local)
                        for y in range(fy // size * size, fy + extent, size)
                        for x in range(fx // size * size, fx + extent, size)
                    ),
                )
    intersection = union = 0
    for x, y, plane in db.execute(
        "SELECT x,y,plane FROM agreement_inputs GROUP BY x,y,plane HAVING COUNT(DISTINCT side)=2"
    ):
        total = np.zeros((2, size, size), np.float32)
        weight = np.zeros_like(total)
        for side, local, path, fx, fy, extent in db.execute(
            "SELECT a.side,a.local_plane,f.path,f.x0,f.y0,f.size FROM agreement_inputs a JOIN fragments f ON a.fragment=f.id WHERE a.x=? AND a.y=? AND a.plane=? ORDER BY a.fragment",
            (x, y, plane),
        ):
            x0, y0, x1, y1 = (
                max(x, fx),
                max(y, fy),
                min(x + size, fx + extent),
                min(y + size, fy + extent),
            )
            src = np.s_[local, y0 - fy : y1 - fy, x0 - fx : x1 - fx]
            dst = np.s_[side, y0 - y : y1 - y, x0 - x : x1 - x]
            arrays = cache.get(path)
            valid = arrays["valid"][src]
            total[dst] += arrays["probability"][src].astype(np.float32) * valid
            weight[dst] += valid
        total /= np.maximum(weight, 1)
        shared = (weight[0] > 0) & (weight[1] > 0)
        ma, mb = (total >= threshold) & shared[None]
        intersection += int((ma & mb).sum())
        union += int((ma | mb).sum())
    return intersection / max(union, 1), intersection


def reconcile(
    output,
    *,
    mask_threshold=0.5,
    link_threshold=None,
    target_distance=24.0,
    ambiguity_margin=0.15,
):
    """Mutual-best links on shared valid planes; uncalibrated links remain proposals.

    link_threshold should be selected on validation donors, never held-out test.
    Global box overlap alone is not identity evidence. No links bridge missing z.
    """
    if not 0 < mask_threshold < 1 or target_distance <= 0 or ambiguity_margin < 0:
        raise ValueError("Invalid reconstruction settings")
    if link_threshold is not None and not 0 < link_threshold <= 1:
        raise ValueError("Invalid validation-selected link threshold")
    output = Path(output)
    db = sqlite3.connect(output / "work.sqlite")
    db.execute("DROP TABLE IF EXISTS links")
    db.execute(
        "CREATE TABLE links(a TEXT,b TEXT,score REAL,supported INTEGER,status TEXT)"
    )
    db.execute("CREATE INDEX links_a ON links(a)")
    db.execute("CREATE INDEX links_b ON links(b)")
    db.execute("DROP TABLE IF EXISTS identities")
    db.execute("CREATE TABLE identities(id TEXT PRIMARY KEY,parent TEXT)")
    db.execute("INSERT INTO identities SELECT id,id FROM boxes")
    db.execute("CREATE INDEX IF NOT EXISTS identities_parent ON identities(parent)")

    def root(x):
        return db.execute("SELECT parent FROM identities WHERE id=?", (x,)).fetchone()[
            0
        ]

    cache = FragmentCache()
    try:
        for a in db.execute("SELECT * FROM boxes ORDER BY plane,id"):
            candidates = db.execute(
                "SELECT * FROM boxes WHERE plane=? AND x BETWEEN ? AND ? AND y BETWEEN ? AND ?",
                (
                    a[1] + 1,
                    a[2] - target_distance,
                    a[2] + target_distance,
                    a[3] - target_distance,
                    a[3] + target_distance,
                ),
            ).fetchall()
            for b in candidates:
                score, support = _agreement(db, a[0], b[0], mask_threshold, cache)
                if support:
                    db.execute(
                        "INSERT INTO links VALUES (?,?,?,?,?)",
                        (a[0], b[0], score, support, "proposed"),
                    )
        db.commit()
        for a, b, score, support, _ in db.execute(
            "SELECT * FROM links ORDER BY score DESC,a,b"
        ):
            competitors = [
                r[0]
                for r in db.execute(
                    "SELECT score FROM links WHERE (a=? OR b=?) AND NOT (a=? AND b=?)",
                    (a, b, a, b),
                )
            ]
            status = "unresolved"
            if (
                link_threshold is not None
                and score >= link_threshold
                and (not competitors or score - max(competitors) >= ambiguity_margin)
            ):
                ra, rb = root(a), root(b)
                # Transitive chains cannot contain two distinct detections on one plane.
                planes = [
                    r[0]
                    for r in db.execute(
                        "SELECT boxes.plane FROM boxes JOIN identities ON boxes.id=identities.id WHERE identities.parent IN (?,?)",
                        (ra, rb),
                    )
                ]
                if len(planes) == len(set(planes)):
                    status = "accepted"
                    db.execute(
                        "UPDATE identities SET parent=? WHERE parent IN (?,?)",
                        (min(ra, rb), ra, rb),
                    )
            db.execute("UPDATE links SET status=? WHERE a=? AND b=?", (status, a, b))
        with (output / "links.jsonl").open("w") as f:
            for a, b, score, support, status in db.execute(
                "SELECT * FROM links ORDER BY a,b"
            ):
                f.write(
                    json.dumps(
                        dict(
                            a=a,
                            b=b,
                            overlap_score=score,
                            supporting_pixels=support,
                            status=status,
                        )
                    )
                    + "\n"
                )
        with (output / "identities.jsonl").open("w") as f:
            for (bid,) in db.execute("SELECT id FROM identities ORDER BY id"):
                f.write(json.dumps(dict(detection_id=bid, cell_id=root(bid))) + "\n")
        db.commit()
        atomic_json(
            output / "reconstruction.json",
            dict(
                schema_version=1,
                mask_threshold=mask_threshold,
                link_threshold=link_threshold,
                target_distance_px=target_distance,
                ambiguity_margin=ambiguity_margin,
                physical_measurements=False,
                masks="fragments/*.npz",
                identities="identities.jsonl",
                links="links.jsonl",
                note="Sparse overlapping probability fragments; unresolved links and crop/volume boundaries require review. Focal appearances are not verified optical 3D.",
            ),
        )
    finally:
        db.close()
    from .export import export_masks

    export_masks(output, threshold=mask_threshold)
    return output / "reconstruction.json"


def run(detector, segmenter, manifest, output, **kwargs):
    output = Path(output)
    boxes = detect(
        detector,
        manifest,
        output / "detection",
        threshold=kwargs.get("threshold", 0.3),
        halo=kwargs.get("halo"),
        device=kwargs.get("device", "auto"),
        save_crops=False,
    )
    segment_boxes(
        segmenter,
        manifest,
        boxes,
        output / "segmentation",
        device=kwargs.get("device", "auto"),
    )
    return reconcile(
        output / "segmentation", link_threshold=kwargs.get("link_threshold")
    )
