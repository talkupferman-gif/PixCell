"""Two-model object classes: whole cells versus fragments."""

from __future__ import annotations

WHOLE_CELL = "whole_cell"
FRAGMENT = "fragment"
CLASSES = (WHOLE_CELL, FRAGMENT)
CLASS_TO_ID = {WHOLE_CELL: 0, FRAGMENT: 1}
ID_TO_CLASS = {0: WHOLE_CELL, 1: FRAGMENT}


def normalize_object_class(value: object) -> str:
    text = str(value or WHOLE_CELL).strip().lower().replace("-", "_")
    if text in {"fragment", "fragments", "frag"}:
        return FRAGMENT
    return WHOLE_CELL


def class_id(value: object) -> int:
    return CLASS_TO_ID[normalize_object_class(value)]


def skip_quality_zero(rating: object) -> bool:
    try:
        return int(rating) == 0
    except (TypeError, ValueError):
        return False


def proposal_class_from_store(conn, proposal_id: int) -> str:
    try:
        columns = {row[1] for row in conn.execute("pragma table_info(raw)")}
        if "class" not in columns:
            return WHOLE_CELL
        row = conn.execute("select class from raw where id=?", (proposal_id,)).fetchone()
    except Exception:
        return WHOLE_CELL
    return class_from_id(row[0] if row else 0)


def class_from_id(value: object) -> str:
    try:
        ident = int(value)
    except (TypeError, ValueError):
        return WHOLE_CELL
    return ID_TO_CLASS.get(ident, WHOLE_CELL)
