"""SQLite per-stack checkpoints and a bounded journal of committed editor actions."""
import json
import zlib
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import Boolean, Integer, LargeBinary, String, event, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from annotator_platform.db.models import Base

# Parent-to-child order. The expression selects the owning stack from one row.
TABLES = {
    "source_stacks": "{row}.id",
    "stack_planes": "{row}.stack_id",
    "work_regions": "{row}.stack_id",
    "cells": "{row}.stack_id",
    "cell_plane_masks": "(SELECT stack_id FROM cells WHERE id={row}.cell_id)",
    "coverage_regions": "{row}.stack_id",
    "cascade_items": "{row}.stack_id",
    "detection_tiles": "{row}.stack_id",
    "detector_proposal_reviews": "(SELECT stack_id FROM detection_tiles WHERE id={row}.tile_id)",
    "cell_sets": "{row}.source_stack_id",
}


class Entry(Base):
    __tablename__ = "stack_history_entries"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    stack_id: Mapped[str] = mapped_column(String, index=True)
    user_id: Mapped[str] = mapped_column(String)
    kind: Mapped[str] = mapped_column(String)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created: Mapped[str] = mapped_column(String)
    operation: Mapped[str | None] = mapped_column(String)
    payload: Mapped[bytes] = mapped_column(LargeBinary)
    __table_args__ = {"sqlite_autoincrement": True}

    def content(self):
        return json.loads(zlib.decompress(self.payload))


def entries(db, stack, kind, **filters):
    return db.query(Entry).filter_by(stack_id=stack, kind=kind, **filters).order_by(Entry.id)


def append(db, stack, kind, user_id, state, operation=None):
    filters = {"user_id": user_id} if kind == "edit" else {}
    group = entries(db, stack, kind, **filters)
    group.order_by(None).filter_by(active=False).delete(synchronize_session="fetch")
    item = Entry(stack_id=stack, kind=kind, user_id=user_id, operation=operation,
                 created=datetime.now(timezone.utc).isoformat(),
                 payload=zlib.compress(json.dumps(state, separators=(",", ":")).encode()))
    db.add(item)
    db.flush()
    if kind in ("edit", "save"):
        for expired in group.all()[:-(10 if kind == "edit" else 6)]:
            db.delete(expired)
    return item


def pk(table):
    return tuple(Base.metadata.tables[table].primary_key.columns.keys())


def capture(db, stack):
    conn = db.connection()
    return {
        table: {json.dumps([row[key] for key in pk(table)]): dict(row) for row in conn.exec_driver_sql(
            f"SELECT t.* FROM {table} t WHERE {expression.format(row='t')}=?", (stack,)
        ).mappings()}
        for table, expression in TABLES.items()
    }


def reserve(db):
    db.connection().exec_driver_sql("UPDATE stack_history_entries SET active=active WHERE 0")


def seed(db):
    if db.get_bind().dialect.name != "sqlite":
        return
    reserve(db)
    for stack, in db.connection().exec_driver_sql(
        "SELECT id FROM source_stacks s WHERE NOT EXISTS "
        "(SELECT 1 FROM stack_history_entries h WHERE h.stack_id=s.id AND h.kind='save')"
    ):
        append(db, stack, "save", "", capture(db, stack))
    db.commit()


def track(db, user_id):
    if db.get_bind().dialect.name != "sqlite":
        return
    conn = db.connection()
    if not conn.info.get("pixcell_history_triggers"):
        conn.exec_driver_sql("CREATE TEMP TABLE IF NOT EXISTS pixcell_history_actor (id TEXT)")
        conn.exec_driver_sql("""CREATE TEMP TABLE IF NOT EXISTS pixcell_history_changes
                              (stack TEXT, table_name TEXT, old_row TEXT, new_row TEXT)""")
        for table, scope in TABLES.items():
            columns = Base.metadata.tables[table].columns.keys()
            def row(alias):
                fields = ", ".join(f"'{column}', {alias}.\"{column}\"" for column in columns)
                return f"json_object({fields})"
            for event_name, owner, before, after in (
                ("insert", "NEW", "NULL", row("NEW")),
                ("update", "NEW", row("OLD"), row("NEW")),
                ("delete", "OLD", row("OLD"), "NULL"),
            ):
                conn.exec_driver_sql(f"""CREATE TEMP TRIGGER IF NOT EXISTS history_{table}_{event_name}
                    AFTER {event_name} ON main.{table}
                    WHEN EXISTS(SELECT 1 FROM pixcell_history_actor)
                    BEGIN
                    INSERT INTO pixcell_history_changes VALUES
                    ({scope.format(row=owner)}, '{table}', {before}, {after});
                    END""")
        conn.info["pixcell_history_triggers"] = True
    conn.exec_driver_sql("INSERT INTO pixcell_history_actor VALUES (?)", (user_id,))
    db.info["pixcell_history_actor"] = user_id


@event.listens_for(Session, "after_rollback")
def clear_tracking(db):
    db.info.pop("pixcell_history_actor", None)


@event.listens_for(Session, "before_commit")
def record(db):
    actor = db.info.pop("pixcell_history_actor", None)
    if not actor:
        return
    db.flush()
    conn = db.connection()
    changes = {}
    for stack, table, old, new in conn.exec_driver_sql(
        "SELECT * FROM pixcell_history_changes ORDER BY rowid"
    ):
        if stack is None:
            continue
        before, after = json.loads(old or "null"), json.loads(new or "null")
        identity = json.dumps([(before or after)[col] for col in pk(table)])
        pairs = changes.setdefault(stack, {}).setdefault(table, {})
        pairs[identity] = [pairs.get(identity, [before])[0], after]
    conn.exec_driver_sql("DELETE FROM pixcell_history_actor")
    conn.exec_driver_sql("DELETE FROM pixcell_history_changes")
    for stack, tables in changes.items():
        if not entries(db, stack, "save").first():
            append(db, stack, "save", "", capture(db, stack))
            continue
        cleaned = {table: {key: pair for key, pair in rows.items()
                           if comparable(pair[0]) != comparable(pair[1])}
                   for table, rows in tables.items()}
        if any(cleaned.values()):
            append(db, stack, "edit", actor, cleaned)


def comparable(row):
    if row is None:
        return None
    return {k: v for k, v in row.items() if k not in {"version", "revision", "updated_at"}}


def difference(before, after):
    return {table: {
        key: [before[table].get(key), after[table].get(key)]
        for key in before[table].keys() | after[table].keys()
        if comparable(before[table].get(key)) != comparable(after[table].get(key))
    } for table in TABLES}


def apply(db, stack, changes, index):
    conn = db.connection()
    max_seen = 0
    for table, rows in changes.items():
        where = " AND ".join(f'"{key}"=?' for key in pk(table))
        for identity, pair in rows.items():
            current = conn.exec_driver_sql(f"SELECT * FROM {table} WHERE {where}",
                                          tuple(json.loads(identity))).mappings().first()
            if current:
                max_seen = max(max_seen, current.get("version", 0), current.get("revision", 0))
            if comparable(current) != comparable(pair[1 - index]):
                raise HTTPException(409, "This annotation changed after your edit.")
    revision = conn.exec_driver_sql(
        """INSERT INTO stack_revisions(stack_id, revision) VALUES (?,1)
           ON CONFLICT(stack_id) DO UPDATE SET revision=revision+1 RETURNING revision""", (stack,)
    ).scalar()
    for table in reversed(TABLES):
        where = " AND ".join(f'"{key}"=?' for key in pk(table))
        for identity, pair in changes.get(table, {}).items():
            if pair[index] is None:
                conn.exec_driver_sql(f"DELETE FROM {table} WHERE {where}", tuple(json.loads(identity)))
    for table in TABLES:
        for pair in changes.get(table, {}).values():
            if pair[index] is None:
                continue
            row = dict(pair[index])
            for name in ("version", "revision"):
                if name in row:
                    row[name] = max(revision, max_seen + 1, *(value[name] + 1 for value in pair if value))
            columns = ",".join(f'"{col}"' for col in row)
            params = ",".join("?" for _ in row)
            updates = ",".join(f'"{col}"=excluded."{col}"' for col in row if col not in pk(table))
            conn.exec_driver_sql(f"INSERT INTO {table} ({columns}) VALUES ({params}) "
                                 f"ON CONFLICT DO UPDATE SET {updates}", tuple(row.values()))
    db.expire_all()
    return revision
