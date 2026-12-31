"""Tile- and stack-level commit, discard and undo for Stage-1 detector proposals.

A detector run keeps its proposals in ``output/boxes.sqlite`` (already de-duplicated across
overlapping windows). ``ProposalReview`` rows record what happened to each proposal:
``box_id`` set means committed as a box, ``box_id`` null means discarded.

Ownership: a proposal belongs to the one tile of the run whose rectangle contains the box
centre (the nearest tile centre when several contain it). This is what keeps the 512 px
tile overlaps from producing duplicate boxes.

Whole-plane runs can hold hundreds of thousands of proposals in a store of several hundred
MB on a network disk. The first time a run's results are used, a compact per-run index
(``<storage>/detector-index/<job>.sqlite``: proposal, score, box, owner tile) is built once in
the background; everything after that is an indexed query.

Committed boxes are stored exactly like hand-drawn ones. ``source_run``, ``source_model`` and
``proposal_id`` are provenance only: they undo a commit, keep the review table consistent and
let the editor show which model a box came from.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import tempfile
import threading
import uuid
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path

import numpy as np
from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError

from annotator_platform.db.simple_flow import DetectionTile, ProposalReview
from annotator_platform.services.object_classes import class_from_id

DUPLICATE_IOU = 0.5
CHUNK = 500
MIN_SCORE = 0.05  # the lowest confidence the panel can ask for
INDEX_VERSION = 2


class StaleTile(Exception):
    """The tile changed between loading it and committing to it."""


def store_path(job) -> Path | None:
    return Path(job.output_path) / "boxes.sqlite" if job.output_path else None


# --- geometry -------------------------------------------------------------------------


def run_tiles(cfg: dict) -> list[tuple[str, float, float, float, float]]:
    return [(tid, *map(float, rect)) for tid, rect in cfg.get("tiles", [])]


class TileIndex:
    """Finds the owner tile of a box centre without scanning every tile of a large run."""

    def __init__(self, tiles):
        self.size = max([max(w, h) for _, _, _, w, h in tiles] or [1.0]) or 1.0
        self.buckets: dict[tuple[int, int], list] = {}
        for tile in tiles:
            _, x, y, w, h = tile
            for i in range(int(x // self.size), int((x + w) // self.size) + 1):
                for j in range(int(y // self.size), int((y + h) // self.size) + 1):
                    self.buckets.setdefault((i, j), []).append(tile)

    def owner(self, xyxy) -> str | None:
        cx, cy = (xyxy[0] + xyxy[2]) / 2, (xyxy[1] + xyxy[3]) / 2
        return owner_of(xyxy, self.buckets.get((int(cx // self.size), int(cy // self.size)), ()))


def owner_of(xyxy, tiles) -> str | None:
    cx, cy = (xyxy[0] + xyxy[2]) / 2, (xyxy[1] + xyxy[3]) / 2
    best, best_distance = None, None
    for tile_id, x, y, w, h in tiles:
        if x <= cx <= x + w and y <= cy <= y + h:
            distance = (cx - (x + w / 2)) ** 2 + (cy - (y + h / 2)) ** 2
            if best is None or distance < best_distance:
                best, best_distance = tile_id, distance
    return best


def iou(a, b) -> float:
    inter = max(0.0, min(a[2], b[2]) - max(a[0], b[0])) * max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / max(1e-12, union)


def duplicate_mask(boxes: list[list[float]], existing: list[list[float]]) -> np.ndarray:
    """True for each box that overlaps an existing box with IoU >= DUPLICATE_IOU."""
    found = np.zeros(len(boxes), dtype=bool)
    if not boxes or not existing:
        return found
    other = np.asarray(existing, dtype=np.float64)
    other_area = (other[:, 2] - other[:, 0]) * (other[:, 3] - other[:, 1])
    step = max(1, 2_000_000 // len(other))
    for start in range(0, len(boxes), step):
        part = np.asarray(boxes[start : start + step], dtype=np.float64)
        width = np.minimum(part[:, None, 2], other[None, :, 2]) - np.maximum(part[:, None, 0], other[None, :, 0])
        height = np.minimum(part[:, None, 3], other[None, :, 3]) - np.maximum(part[:, None, 1], other[None, :, 1])
        inter = np.clip(width, 0, None) * np.clip(height, 0, None)
        area = (part[:, 2] - part[:, 0]) * (part[:, 3] - part[:, 1])
        union = area[:, None] + other_area[None, :] - inter
        found[start : start + step] = (inter / np.maximum(union, 1e-12) >= DUPLICATE_IOU).any(axis=1)
    return found


# --- per-run index ----------------------------------------------------------------------


def index_path(job_id: str) -> Path:
    from annotator_platform.config import get_settings

    return get_settings().storage_path("detector-index") / f"{job_id}.sqlite"


def _signature(source: Path) -> str:
    stat = Path(source).stat()
    return f"{INDEX_VERSION}:{stat.st_size}:{stat.st_mtime_ns}"


def _connect(path: Path):
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)


@contextmanager
def open_index(index: Path):
    """Read-only connection to the run index, served from a copy on local disk.

    The index lives on the shared disk next to the app data; querying it once per tile over the
    network is slow, and it is only a few tens of MB, so each process keeps a local copy.
    """
    stat = Path(index).stat()
    folder = Path(tempfile.gettempdir()) / "astroseg-detector-index"
    local = folder / f"{Path(index).stem}-{stat.st_size}-{stat.st_mtime_ns}.sqlite"
    if not local.is_file():
        folder.mkdir(parents=True, exist_ok=True)
        tmp = local.with_name(local.name + f".{os.getpid()}.{threading.get_ident()}.tmp")
        shutil.copyfile(index, tmp)
        os.replace(tmp, local)
        for old in folder.glob(f"{Path(index).stem}-*.sqlite"):
            if old != local:
                old.unlink(missing_ok=True)
    conn = _connect(local)
    try:
        yield conn
    finally:
        conn.close()


def prepared(job_id: str, source: Path) -> Path | None:
    """The index of this run if it was built from the current store."""
    dest = index_path(job_id)
    if not dest.is_file() or not Path(source).is_file():
        return None
    try:
        with closing(_connect(dest)) as conn:
            row = conn.execute("select value from meta where key='source'").fetchone()
    except sqlite3.Error:
        return None
    return dest if row and row[0] == _signature(source) else None


def build_index(source: Path, dest: Path, tiles) -> None:
    """Copy every proposal at or above MIN_SCORE with the tile that owns it."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + f".{os.getpid()}.building")
    tmp.unlink(missing_ok=True)
    owners = TileIndex(tiles)
    try:
        with closing(_connect(source)) as src, closing(sqlite3.connect(tmp)) as out:
            out.execute("create table p(id integer primary key, score real, x0 real, y0 real, x1 real, y1 real, owner text, class integer default 0)")
            out.execute("create table meta(key text primary key, value text)")
            columns = {row[1] for row in src.execute("pragma table_info(raw)")}
            class_sql = "raw.class" if "class" in columns else "0"
            cursor = src.execute(
                f"""select raw.id,raw.score,raw.x0,raw.y0,raw.x1,raw.y1,{class_sql}
                from spatial s cross join raw on raw.id=s.id where raw.score>=?""",
                (MIN_SCORE,),
            )
            while True:
                rows = cursor.fetchmany(20000)
                if not rows:
                    break
                keep = []
                for ident, score, x0, y0, x1, y1, class_id in rows:
                    owner = owners.owner((x0, y0, x1, y1))
                    if owner is not None:
                        keep.append((ident, score, x0, y0, x1, y1, owner, int(class_id or 0)))
                out.executemany("insert into p values(?,?,?,?,?,?,?,?)", keep)
            out.execute("create index p_owner_score on p(owner, score)")
            out.execute("create index p_score on p(score)")
            out.execute("insert into meta values('source', ?)", (_signature(source),))
            out.commit()
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)


_LOCK = threading.Lock()
_BUILDS: dict[str, threading.Thread] = {}
_ERRORS: dict[str, str] = {}


def _build_safely(job_id: str, source: Path, tiles) -> None:
    try:
        build_index(source, index_path(job_id), tiles)
        _ERRORS.pop(job_id, None)
    except Exception as exc:  # reported on the next request
        _ERRORS[job_id] = f"{type(exc).__name__}: {exc}"


def ensure_index(job_id: str, source: Path | None, cfg: dict, wait: float = 5.0) -> Path | None:
    """The run's index, started in the background if needed. None while it is still being built."""
    if not source or not Path(source).is_file():
        return None
    ready = prepared(job_id, source)
    if ready:
        return ready
    with _LOCK:
        worker = _BUILDS.get(job_id)
        if worker is None or not worker.is_alive():
            if worker is not None and job_id in _ERRORS:
                raise RuntimeError("Could not prepare the run's results: " + _ERRORS[job_id])
            worker = threading.Thread(
                target=_build_safely, args=(job_id, Path(source), run_tiles(cfg)), daemon=True, name=f"index-{job_id[:8]}"
            )
            _BUILDS[job_id] = worker
            worker.start()
    worker.join(wait)
    ready = prepared(job_id, source)
    if ready is None and not worker.is_alive() and job_id in _ERRORS:
        _BUILDS.pop(job_id, None)
        raise RuntimeError("Could not prepare the run's results: " + _ERRORS.pop(job_id))
    return ready


# --- reading --------------------------------------------------------------------------


def reviewed_ids(db, job_id: str) -> set[int]:
    return set(db.scalars(select(ProposalReview.proposal).where(ProposalReview.job_id == job_id)))


def read_proposals(conn, threshold: float, owner: str | None = None) -> list[tuple[int, float, list[float], int]]:
    """Proposals at or above the threshold, highest score first, optionally for one owner tile."""
    columns = {row[1] for row in conn.execute("pragma table_info(p)")}
    class_sql = "class" if "class" in columns else "0"
    query = f"select id,score,x0,y0,x1,y1,{class_sql} from p where score>=?"
    args: list = [threshold]
    if owner is not None:
        query += " and owner=?"
        args.append(owner)
    rows = conn.execute(query + " order by score desc, id", args).fetchall()
    return [(r[0], r[1], [float(v) for v in r[2:6]], int(r[6] or 0)) for r in rows]


def pending_for_owner(done: set[int], conn, threshold: float, owner: str):
    return [row for row in read_proposals(conn, threshold, owner) if row[0] not in done]


def pending_counts(db, job_id: str, index: Path | None, threshold: float, only_tile: str | None = None) -> dict[str, int]:
    """Unreviewed proposals at or above the threshold per owner tile."""
    if not index:
        return {}
    query = "select owner,count(*) from p where score>=?"
    args: list = [threshold]
    if only_tile:
        query += " and owner=?"
        args.append(only_tile)
    with open_index(index) as conn:
        counts = dict(conn.execute(query + " group by owner", args).fetchall())
        done = sorted(reviewed_ids(db, job_id))
        for start in range(0, len(done), CHUNK):
            part = done[start : start + CHUNK]
            for owner, count in conn.execute(
                f"select owner,count(*) from p where score>=? and id in ({','.join('?' * len(part))}) group by owner",
                [threshold, *part],
            ):
                if owner in counts:
                    counts[owner] -= count
    return {owner: count for owner, count in counts.items() if count > 0 and (not only_tile or owner == only_tile)}


def owners_with_pending(conn, threshold: float, only_tile: str | None) -> list[str]:
    if only_tile:
        return [only_tile]
    return [r[0] for r in conn.execute("select distinct owner from p where score>=? order by owner", (threshold,))]


def summary(db, job_id, cfg, index, threshold, only_tile=None) -> dict:
    """Per-tile pending, committed and discarded counts for one run."""
    tiles = {
        tid: dict(pending=0, committed=0, discarded=0)
        for tid, *_ in run_tiles(cfg)
        if only_tile is None or tid == only_tile
    }
    for tile_id, count in pending_counts(db, job_id, index, threshold, only_tile).items():
        if tile_id in tiles:
            tiles[tile_id]["pending"] = count
    rows = db.execute(
        select(ProposalReview.tile_id, ProposalReview.box_id.is_(None), func.count())
        .where(ProposalReview.job_id == job_id)
        .group_by(ProposalReview.tile_id, ProposalReview.box_id.is_(None))
    )
    for tile_id, discarded, count in rows:
        if tile_id in tiles:
            tiles[tile_id]["discarded" if discarded else "committed"] += count
    totals = {key: sum(t[key] for t in tiles.values()) for key in ("pending", "committed", "discarded")}
    return dict(threshold=threshold, tiles=tiles, **totals)


# --- acting ---------------------------------------------------------------------------


def _neighbor_boxes(db, tile) -> list[list[float]]:
    """Live boxes of the tiles that overlap this tile in the same grid."""
    rows = db.scalars(
        select(DetectionTile).where(
            DetectionTile.id != tile.id,
            DetectionTile.plane_id == tile.plane_id,
            DetectionTile.tile_size == tile.tile_size,
            DetectionTile.overlap == tile.overlap,
            DetectionTile.x < tile.x + tile.width,
            DetectionTile.x + DetectionTile.width > tile.x,
            DetectionTile.y < tile.y + tile.height,
            DetectionTile.y + DetectionTile.height > tile.y,
        )
    )
    return [b["xyxy"] for other in rows for b in json.loads(other.boxes_json or "[]") if not b.get("deleted")]


BATCH = 25  # tiles per database transaction; each commit on a network disk costs a fraction of a second


def commit(db, job_id, cfg, index, threshold, only_tile=None, expected_version=None) -> dict:
    """Turn pending proposals into ordinary boxes on their owner tiles."""
    result = dict(committed=0, duplicates=0, complete_tiles=0, skipped_complete=0, conflicts=0, tiles_changed=0)
    if not index:
        return result
    with open_index(index) as conn:
        _commit_all(db, job_id, conn, threshold, only_tile, expected_version, result, cfg.get("model_name"))
    return result


def _commit_all(db, job_id, conn, threshold, only_tile, expected_version, result, label=None) -> None:
    done = reviewed_ids(db, job_id)
    staged: list[dict] = []  # tiles changed in the open transaction

    def flush():
        db.commit()
        for stats in staged:
            result["committed"] += stats["added"]
            result["duplicates"] += stats["duplicates"]
            result["tiles_changed"] += 1
        staged.clear()

    def alone(tile_id):
        """Commit one tile in its own transaction."""
        try:
            stats = _stage_tile(db, job_id, tile_id, conn, threshold, reviewed_ids(db, job_id), result, None, label=label)
            if stats:
                staged.append(stats)
            flush()
        except IntegrityError:
            db.rollback()
            staged.clear()
            result["conflicts"] += len(pending_for_owner(reviewed_ids(db, job_id), conn, threshold, tile_id))

    for tile_id in owners_with_pending(conn, threshold, only_tile):
        try:
            stats = _stage_tile(db, job_id, tile_id, conn, threshold, done, result, expected_version, label=label)
        except IntegrityError:
            # Another writer got there first: drop the open transaction and redo its tiles one by one.
            db.rollback()
            again = [s["tile"] for s in staged] + [tile_id]
            staged.clear()
            for other in again:
                alone(other)
            continue
        if stats:
            staged.append(stats)
        if len(staged) >= BATCH:
            flush()
    if staged:
        flush()


def _stage_tile(db, job_id, tile_id, conn, threshold, done, result, expected_version, label=None) -> dict | None:
    """Add one tile's pending proposals to the open transaction. None if nothing changed."""
    proposals = pending_for_owner(done, conn, threshold, tile_id)
    if not proposals:
        return None
    tile = db.get(DetectionTile, tile_id)
    if tile is None:
        return None
    if tile.complete:
        result["complete_tiles"] += 1
        result["skipped_complete"] += len(proposals)
        return None
    if expected_version is not None and tile.version != expected_version:
        raise StaleTile()
    version = tile.version
    boxes = json.loads(tile.boxes_json or "[]")
    # Proposals of one run are already de-duplicated against each other, so each one is
    # only compared with what was on this tile and its neighbours before the commit.
    existing = [b["xyxy"] for b in boxes if not b.get("deleted")] + _neighbor_boxes(db, tile)
    duplicate = duplicate_mask([p[2] for p in proposals], existing)
    reviews, added, duplicates = [], 0, 0
    for (proposal, _score, xyxy, class_id), is_duplicate in zip(proposals, duplicate):
        if is_duplicate:
            reviews.append(dict(job_id=job_id, proposal=proposal, tile_id=tile_id, box_id=None))
            duplicates += 1
            continue
        ident = uuid.uuid4().hex
        boxes.append(
            dict(
                id=ident,
                xyxy=xyxy,
                target_xy=[(xyxy[0] + xyxy[2]) / 2, (xyxy[1] + xyxy[3]) / 2],
                deleted=False,
                source_run=job_id,
                **({"source_model": label} if label else {}),
                proposal_id=proposal,
                object_class=class_from_id(class_id),
            )
        )
        reviews.append(dict(job_id=job_id, proposal=proposal, tile_id=tile_id, box_id=ident))
        added += 1
    changed = db.execute(
        update(DetectionTile)
        .where(
            DetectionTile.id == tile_id,
            DetectionTile.complete == False,  # noqa: E712
            DetectionTile.version == version,
        )
        .values(version=version + 1, boxes_json=json.dumps(boxes), updated_at=datetime.utcnow())
    )
    if not changed.rowcount:
        raise IntegrityError("tile changed", None, None)
    for start in range(0, len(reviews), CHUNK):
        db.execute(ProposalReview.__table__.insert(), reviews[start : start + CHUNK])
    db.expire(tile)
    return dict(tile=tile_id, added=added, duplicates=duplicates)

def discard(db, job_id, cfg, index, threshold, only_tile=None) -> dict:
    """Mark pending proposals as rejected so they never show up again."""
    total, waiting = 0, 0
    if not index:
        return dict(discarded=0)
    done = reviewed_ids(db, job_id)
    with open_index(index) as conn:
        for tile_id in owners_with_pending(conn, threshold, only_tile):
            rows = [
                dict(job_id=job_id, proposal=proposal, tile_id=tile_id, box_id=None)
                for proposal, *_rest in pending_for_owner(done, conn, threshold, tile_id)
            ]
            for start in range(0, len(rows), CHUNK):
                db.execute(sqlite_insert(ProposalReview).on_conflict_do_nothing(), rows[start : start + CHUNK])
            total += len(rows)
            waiting += 1
            if waiting >= BATCH:
                db.commit()
                waiting = 0
    db.commit()
    return dict(discarded=total)


def undo_commit(db, job_id, only_tile=None) -> dict:
    """Remove the still-present boxes this run committed and return their proposals to pending."""
    result = dict(removed=0, complete_tiles=0, skipped_complete=0, conflicts=0, tiles_changed=0)
    query = select(ProposalReview.tile_id).where(ProposalReview.job_id == job_id, ProposalReview.box_id.is_not(None))
    if only_tile:
        query = query.where(ProposalReview.tile_id == only_tile)
    waiting = 0
    for tile_id in sorted(set(db.scalars(query))):
        tile = db.get(DetectionTile, tile_id)
        if tile is None:
            continue
        boxes = json.loads(tile.boxes_json or "[]")
        mine = {b["id"] for b in boxes if b.get("source_run") == job_id and not b.get("deleted")}
        if not mine:
            continue
        if tile.complete:
            result["complete_tiles"] += 1
            result["skipped_complete"] += len(mine)
            continue
        kept = [b for b in boxes if b["id"] not in mine]
        changed = db.execute(
            update(DetectionTile)
            .where(
                DetectionTile.id == tile_id,
                DetectionTile.complete == False,  # noqa: E712
                DetectionTile.version == tile.version,
            )
            .values(version=tile.version + 1, boxes_json=json.dumps(kept), updated_at=datetime.utcnow())
        )
        if not changed.rowcount:
            result["conflicts"] += len(mine)
            continue
        for start in range(0, len(mine), CHUNK):
            db.execute(
                delete(ProposalReview).where(
                    ProposalReview.job_id == job_id, ProposalReview.box_id.in_(sorted(mine)[start : start + CHUNK])
                )
            )
        db.expire(tile)
        result["removed"] += len(mine)
        result["tiles_changed"] += 1
        waiting += 1
        if waiting >= BATCH:
            db.commit()
            waiting = 0
    db.commit()
    return result


def delete_run(db, job, cfg, remove_boxes: bool, storage_root: Path) -> dict:
    """Delete a run for good: its proposals, review records, index, files and the run itself.

    With ``remove_boxes`` the boxes it committed are removed too, except on complete tiles.
    Boxes that stay keep the model's name, so the editor can still say where they came from.
    Files are only deleted inside this app's own job folder; a run copied from another
    deployment points at that deployment's storage, which is left alone.
    """
    job_id = job.id
    result = dict(removed=0, kept=0, complete_tiles=0, files_removed=False)
    if remove_boxes:
        undone = undo_commit(db, job_id)
        result.update(removed=undone["removed"], complete_tiles=undone["complete_tiles"])
    label = cfg.get("model_name") or "Model"
    owners = select(ProposalReview.tile_id).where(ProposalReview.job_id == job_id, ProposalReview.box_id.is_not(None))
    for tile_id in sorted(set(db.scalars(owners))):
        tile = db.get(DetectionTile, tile_id)
        boxes = json.loads(tile.boxes_json or "[]") if tile else []
        mine = [b for b in boxes if b.get("source_run") == job_id]
        if not mine:
            continue
        for box in mine:
            box.setdefault("source_model", label)
        result["kept"] += sum(not b.get("deleted") for b in mine)
        tile.boxes_json = json.dumps(boxes)
        tile.version += 1
        tile.updated_at = datetime.utcnow()
    db.execute(delete(ProposalReview).where(ProposalReview.job_id == job_id))
    workdir = Path(job.output_path).parent if job.output_path else None
    db.delete(job)
    db.commit()

    index_path(job_id).unlink(missing_ok=True)
    for local in (Path(tempfile.gettempdir()) / "astroseg-detector-index").glob(f"{job_id}-*.sqlite"):
        local.unlink(missing_ok=True)
    jobs = Path(storage_root).resolve()
    if workdir and workdir.name == job_id and workdir.resolve().parent == jobs:
        shutil.rmtree(workdir, ignore_errors=True)
        result["files_removed"] = not workdir.exists()
    return result
