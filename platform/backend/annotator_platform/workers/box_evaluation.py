"""Localize validation errors and compute one-class precision/recall and AP50."""

import sqlite3
from collections import defaultdict
from pathlib import Path

import openslide
from box_windows import infer, iou


def evaluate(detector, snapshot, folder):
    groups = defaultdict(list)
    for tile in snapshot:
        if tile["split"] == "val":
            groups[tile["slide"]].append(tile)
    if not groups:
        return None
    folder.mkdir()
    ranked = []
    errors = defaultdict(list)
    total = 0
    for index, (path, tiles) in enumerate(groups.items()):
        store = folder / f"plane-{index}.sqlite"
        with openslide.OpenSlide(path) as slide:
            infer(slide, detector, [(t["tile_id"], t["rect"]) for t in tiles], store)
        truth = {tuple(box): t["tile_id"] for t in tiles for box in t["boxes"]}
        total += len(truth)
        # Match only intersecting labels, with one match per ground-truth cell.
        db = sqlite3.connect(store)
        try:
            db.execute("create virtual table temp.truth using rtree(id,x0,x1,y0,y1)")
            labels = list(truth)
            db.executemany(
                "insert into truth values(?,?,?,?,?)",
                [(i, a, c, b, d) for i, (a, b, c, d) in enumerate(labels)],
            )
            for (
                score,
                a,
                b,
                c,
                d,
            ) in db.execute("""select score,r.x0,r.y0,r.x1,r.y1 from raw r
                    join spatial s on r.id=s.id order by score desc,r.id"""):
                box = [a, b, c, d]
                candidates = db.execute(
                    "select id from truth where x0<? and x1>? and y0<? and y1>?",
                    (c, a, d, b),
                )
                overlap, match = max(
                    ((iou(box, labels[i]), i) for (i,) in candidates), default=(0, None)
                )
                hit = overlap >= 0.5
                ranked.append((score, hit, overlap))
                if hit:
                    db.execute("delete from truth where id=?", (match,))
                if score >= 0.4 and (not hit or overlap < 0.75):
                    owner = next((t for t in tiles if intersects(box, t["rect"])), None)
                    if owner:
                        errors[owner["tile_id"]].append(
                            dict(
                                kind="loose fit" if hit else "false positive",
                                xyxy=box,
                                score=score,
                                iou=overlap,
                            )
                        )
                if hit and score < 0.4:
                    errors[truth[labels[match]]].append(
                        dict(kind="miss", xyxy=labels[match])
                    )
            for (i,) in db.execute("select id from truth"):
                errors[truth[labels[i]]].append(dict(kind="miss", xyxy=labels[i]))
        finally:
            db.close()
    import json

    for tile_id, rows in errors.items():
        (folder / (tile_id + ".json")).write_text(json.dumps(rows))
    ordered = sorted(ranked, key=lambda r: -r[0])
    hits = 0
    precision = []
    for n, (_, hit, _) in enumerate(ordered, 1):
        hits += hit
        precision.append(hits / n)
    envelope = 0
    ap = 0
    for p, (_, hit, _) in zip(reversed(precision), reversed(ordered)):
        envelope = max(envelope, p)
        if hit:
            ap += envelope
    operating = [r for r in ordered if r[0] >= 0.4]
    matches = [o for _, hit, o in operating if hit]
    return dict(
        ground_truth=total,
        precision=len(matches) / len(operating) if operating else 0,
        recall=len(matches) / total if total else None,
        ap50=ap / total if total else None,
        matched_iou=sum(matches) / len(matches) if matches else None,
        confidence=0.4,
        score_floor=0.05,
    )


def intersects(box, rect):
    x, y, w, h = rect
    return box[0] < x + w and box[1] < y + h and box[2] > x and box[3] > y
