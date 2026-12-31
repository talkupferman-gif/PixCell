"""Native-coordinate inference and an on-disk, spatially indexed proposal store."""

import sqlite3
from contextlib import closing

SIZE, STRIDE = 1024, 768


def starts(length):
    if length <= SIZE:
        return [0]
    return [*range(0, length - SIZE, STRIDE), length - SIZE]


def windows(tile):
    x, y, w, h = tile
    for dy in starts(h):
        for dx in starts(w):
            yield x + dx, y + dy, min(SIZE, w), min(SIZE, h)


def slide_window(slide, window):
    from PIL import Image

    x, y, w, h = window
    image = slide.read_region((x, y), 0, (w, h)).convert("RGB")
    if (w, h) == (SIZE, SIZE):
        return image
    padded = Image.new("RGB", (SIZE, SIZE), "white")
    padded.paste(image)
    return padded


def native_box(coords, window):
    x, y, w, h = window
    a, b, c, d = coords
    a, c = max(0, a), min(w, c)
    b, d = max(0, b), min(h, d)
    if c > a and d > b:
        return x + a, y + b, x + c, y + d


def iou(a, b):
    inter = max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(
        0, min(a[3], b[3]) - max(a[1], b[1])
    )
    return inter / max(
        1e-12, (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    )


def infer(slide, detector, tiles, path, progress_cb=None):
    tile_list = list(tiles)
    planned = []
    for tile_id, rect in tile_list:
        for window in windows(rect):
            planned.append((tile_id, window))
    total = max(1, len(planned))
    done = 0
    if progress_cb:
        progress_cb(0, total)

    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS raw(id INTEGER PRIMARY KEY, window TEXT, x0,y0,x1,y1,score REAL, class INTEGER DEFAULT 0);
            CREATE INDEX IF NOT EXISTS ranked ON raw(score DESC,id);
            CREATE TABLE IF NOT EXISTS processed(window TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS completed(tile TEXT PRIMARY KEY);
            CREATE VIRTUAL TABLE IF NOT EXISTS spatial USING rtree(id,x0,x1,y0,y1);
            CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY, value TEXT);
        """)
        for tile_id, rect in tile_list:
            if db.execute(
                "select 1 from completed where tile=?", (tile_id,)
            ).fetchone():
                # Count skipped completed tiles as finished for progress.
                skipped = sum(1 for _ in windows(rect))
                done += skipped
                if progress_cb:
                    progress_cb(done, total)
                continue
            for window in windows(rect):
                key = ",".join(map(str, window))
                if db.execute(
                    "select 1 from processed where window=?", (key,)
                ).fetchone():
                    done += 1
                    if progress_cb:
                        progress_cb(done, total)
                    continue
                proposals = detector.predict(slide_window(slide, window))
                with db:
                    columns = {row[1] for row in db.execute("pragma table_info(raw)")}
                    if "class" not in columns:
                        db.execute("alter table raw add column class integer default 0")
                    for item in proposals:
                        if len(item) == 3:
                            box, score, ident = item
                        else:
                            box, score = item
                            ident = 0
                        native = native_box(box, window)
                        if native:
                            db.execute(
                                "insert into raw(window,x0,y0,x1,y1,score,class) values(?,?,?,?,?,?,?)",
                                (key, *native, score, int(ident or 0)),
                            )
                    db.execute("insert into processed values(?)", (key,))
                done += 1
                if progress_cb:
                    progress_cb(done, total)
            with db:
                db.execute("insert into completed values(?)", (tile_id,))
        # Publish reconciled identities atomically. The raw query and its window remain immutable.
        with db:
            db.execute("delete from spatial")
            for ident, a, b, c, d, window_key in db.execute(
                "select id,x0,y0,x1,y1,window from raw order by score desc,id"
            ):
                matches = db.execute(
                    "select s.x0,s.y0,s.x1,s.y1,r.window from spatial s join raw r on s.id=r.id where s.x0<? and s.x1>? and s.y0<? and s.y1>?",
                    (c, a, d, b),
                )
                if all(
                    iou((a, b, c, d), other[:4])
                    < (0.95 if other[4] == window_key else 0.65)
                    for other in matches
                ):
                    db.execute(
                        "insert into spatial values(?,?,?,?,?)", (ident, a, c, b, d)
                    )
            db.execute("insert or replace into metadata values('ready','1')")
    if progress_cb:
        progress_cb(total, total)
