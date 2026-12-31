"""Per-stack saved versions and undo/redo."""
import hashlib
import json
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from annotator_platform.api.routes import authorize_request
from annotator_platform.db.models import StackRevision, User
from annotator_platform.db.session import get_db
from annotator_platform.services import stack_history as history
from annotator_platform.services.auth import get_current_user

router = APIRouter(prefix="/stacks/{stack_id}/versions", dependencies=[Depends(authorize_request)])


def supported(db):
    if db.get_bind().dialect.name != "sqlite":
        raise HTTPException(501, "Stack history requires the PixCell SQLite catalog.")


def version(db, stack, ident):
    saved = history.entries(db, stack, "save", id=ident).first()
    if not saved:
        raise HTTPException(404, "This saved version is unavailable.")
    return saved


def token(db, stack, state):
    revision = db.get(StackRevision, stack)
    return hashlib.sha256(json.dumps(
        [revision.revision if revision else 0, state], sort_keys=True
    ).encode()).hexdigest()


@router.get("")
def listing(stack_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    supported(db)
    saves = history.entries(db, stack_id, "save").with_entities(history.Entry.id, history.Entry.user_id, history.Entry.created, history.Entry.active).all()
    users = dict(db.execute(select(User.id, User.username).where(
        User.id.in_({v.user_id for v in saves})
    )).all())
    actions = history.entries(db, stack_id, "edit", user_id=user.id).with_entities(history.Entry.active).all()
    rev = db.get(StackRevision, stack_id)
    generation = history.entries(db, stack_id, "generation").with_entities(history.Entry.id).first()
    return {
        "versions": [{"id": v.id, "author": users.get(v.user_id, "Baseline"),
                      "time": v.created, "active": v.active} for v in reversed(saves)],
        "undo": any(action.active for action in actions),
        "redo": any(not action.active for action in actions),
        "generation": generation.id if generation else 0,
        "revision": rev.revision if rev else 0,
    }


class Save(BaseModel):
    operation_id: str = Field(min_length=1, max_length=64)


@router.post("")
def save(stack_id: str, body: Save, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    supported(db)
    history.reserve(db)
    previous = history.entries(db, stack_id, "receipt", operation=body.operation_id, user_id=user.id).first()
    if previous:
        return previous.content()
    item = history.append(db, stack_id, "save", user.id, history.capture(db, stack_id))
    receipt = {"id": item.id, "time": item.created, "author": user.username}
    history.append(db, stack_id, "receipt", user.id, receipt, body.operation_id)
    db.commit()
    return receipt


@router.get("/{ident:int}")
def inspect(stack_id: str, ident: int, db: Session = Depends(get_db)):
    supported(db)
    saved = version(db, stack_id, ident).content()
    current = history.capture(db, stack_id)
    active = history.entries(db, stack_id, "save", active=True).all()
    masks = saved["cell_plane_masks"]
    return {
        "counts": {table: len(rows) for table, rows in saved.items()},
        "planes": list(saved["stack_planes"].values()),
        "masks": [{k: m[k] for k in ("id", "plane_id", "x", "y", "width", "height")} for m in masks.values()],
        "boxes": [{"plane_id": tile["plane_id"], "boxes": json.loads(tile["boxes_json"])}
                  for tile in saved["detection_tiles"].values()],
        "working_token": token(db, stack_id, current),
        "dirty": not active or any(history.difference(active[-1].content(), current).values()),
    }


@router.get("/{ident:int}/masks/{mask_id}")
def mask(stack_id: str, ident: int, mask_id: str, db: Session = Depends(get_db)):
    saved = version(db, stack_id, ident).content()
    mask_row = saved["cell_plane_masks"].get(json.dumps([mask_id]))
    if not mask_row or not Path(mask_row["mask_path"]).is_file():
        raise HTTPException(404, "Saved mask file is unavailable.")
    return FileResponse(mask_row["mask_path"], media_type="application/x-npy")


class Restore(BaseModel):
    working_token: str
    working: Literal["discard", "save"]


@router.post("/{ident:int}/restore")
def restore(stack_id: str, ident: int, body: Restore, db: Session = Depends(get_db),
            user: User = Depends(get_current_user)):
    supported(db)
    history.reserve(db)
    saved = version(db, stack_id, ident).content()
    current = history.capture(db, stack_id)
    if body.working_token != token(db, stack_id, current):
        raise HTTPException(409, "The stack changed while you were reviewing it. Open the version again.")
    if body.working == "save":
        retained = history.entries(db, stack_id, "save").all()
        if len(retained) == 6 and retained[0].id == ident:
            raise HTTPException(409, "Saving first would expire this version. Cancel or restore without saving.")
        # Preserve the full forward path, including the working state captured here.
        for row in retained:
            row.active = True
        db.flush()
        history.append(db, stack_id, "save", user.id, current)
    history.apply(db, stack_id, history.difference(current, saved), 1)
    for row in history.entries(db, stack_id, "save"):
        row.active = row.id <= ident
    for kind in ("edit", "generation"):
        history.entries(db, stack_id, kind).order_by(None).delete(synchronize_session=False)
    history.append(db, stack_id, "generation", user.id, {})
    db.commit()
    return {"ok": True}


@router.post("/{direction}")
def step(stack_id: str, direction: Literal["undo", "redo"], db: Session = Depends(get_db),
         user: User = Depends(get_current_user)):
    supported(db)
    history.reserve(db)
    undo = direction == "undo"
    actions = history.entries(db, stack_id, "edit", user_id=user.id, active=undo).all()
    if not actions:
        raise HTTPException(409, f"No action to {direction}.")
    item = actions[-1] if undo else actions[0]
    revision = history.apply(db, stack_id, item.content(), 0 if undo else 1)
    item.active = not undo
    db.commit()
    return {"ok": True, "revision": revision}
