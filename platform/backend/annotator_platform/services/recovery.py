"""Object-scoped inverse operations over immutable mask blobs."""

import json
from sqlalchemy import select
from fastapi import HTTPException
from annotator_platform.db.models import (
    Cell,
    CellPlaneMask,
    AnnotationOp,
    CoverageRegion,
)


def capture(db, stack_id, identities):
    state = {}
    for identity in sorted(set(identities)):
        if identity.startswith("coverage:"):
            region = db.get(CoverageRegion, identity.split(":", 1)[1])
            if region is None:
                state[identity] = None
                continue
            if region.stack_id != stack_id:
                raise HTTPException(403, "Cross-stack coverage restore")
            state[identity] = {
                "coverage": {
                    key: getattr(region, key)
                    for key in (
                        "id",
                        "stack_id",
                        "plane_id",
                        "kind",
                        "x",
                        "y",
                        "width",
                        "height",
                    )
                }
            }
            continue
        cell = db.get(Cell, identity)
        if cell is None or cell.deleted:
            state[identity] = None
            continue
        if cell.stack_id != stack_id:
            raise HTTPException(403, "Cross-stack restore")
        fields = [
            "id",
            "stack_id",
            "stable_id",
            "grade",
            "soma_status",
            "truncated",
            "color",
            "notes",
            "origin",
            "review_status",
            "model_confidence",
            "deleted",
        ]
        masks = db.scalars(
            select(CellPlaneMask).where(CellPlaneMask.cell_id == identity)
        ).all()
        state[identity] = {
            "cell": {key: getattr(cell, key) for key in fields},
            "planes": sorted(
                [
                    {
                        key: getattr(pm, key)
                        for key in [
                            "id",
                            "cell_id",
                            "plane_id",
                            "x",
                            "y",
                            "width",
                            "height",
                            "mask_path",
                            "soma_path",
                            "provenance",
                        ]
                    }
                    for pm in masks
                ],
                key=lambda v: v["id"],
            ),
        }
        from annotator_platform.db.cascade import CascadeItem
        linked = [r for r in db.scalars(select(CascadeItem).where(CascadeItem.stack_id == stack_id))
                  if json.loads(r.payload).get('cell_id') == identity and not json.loads(r.payload).get('deleted')]
        if linked:
            state[identity]['cascade_items'] = sorted([dict(key=r.key,kind=r.kind,payload=r.payload,version=r.version) for r in linked],key=lambda r:r['key'])
    return state


def touched(db, stack_id, op_type, payload):
    ids = set(payload.get("cell_ids", [])) | set(payload.get("source_cell_ids", []))
    for key in ("cell_id", "target_cell_id"):
        if payload.get(key):
            ids.add(payload[key])
    if op_type == "erase" and not ids:
        ids.update(
            db.scalars(
                select(Cell.id)
                .join(CellPlaneMask, CellPlaneMask.cell_id == Cell.id)
                .where(
                    Cell.stack_id == stack_id,
                    CellPlaneMask.plane_id == payload["plane_id"],
                )
            ).all()
        )
    return ids


def restore_state(db, stack_id, state):
    for identity, value in state.items():
        if identity.startswith("coverage:"):
            region = db.get(CoverageRegion, identity.split(":", 1)[1])
            if value is None:
                if region:
                    db.delete(region)
            elif region:
                for key, val in value["coverage"].items():
                    setattr(region, key, val)
                region.revision += 1
            else:
                db.add(CoverageRegion(**value["coverage"]))
            continue
        cell = db.get(Cell, identity)
        if value is None:
            if cell:
                cell.deleted = True
                cell.revision += 1
            continue
        if not cell:
            cell = Cell(**value["cell"])
            db.add(cell)
            db.flush()
        else:
            for key, val in value["cell"].items():
                setattr(cell, key, val)
            cell.revision += 1
        for pm in db.scalars(
            select(CellPlaneMask).where(CellPlaneMask.cell_id == identity)
        ).all():
            db.delete(pm)
        db.flush()
        for record in value["planes"]:
            db.add(CellPlaneMask(**record))
    from annotator_platform.db.cascade import CascadeItem
    affected = {identity for identity,value in state.items() if not identity.startswith('coverage:') and (value is None or 'cascade_items' in value)}
    wanted = {r['key']:r for value in state.values() if value for r in value.get('cascade_items',[])}
    rows = {r.key:r for r in db.scalars(select(CascadeItem).where(CascadeItem.stack_id==stack_id))}
    for key,row in rows.items():
        payload=json.loads(row.payload)
        if payload.get('cell_id') in affected and key not in wanted:
            payload['deleted']=True;row.payload=json.dumps(payload);row.version+=1
    for key,record in wanted.items():
        row=rows.get(key)
        if row:
            if row.payload!=record['payload']:
                row.payload=record['payload'];row.version+=1
        else:
            db.add(CascadeItem(stack_id=stack_id,key=key,kind=record['kind'],payload=record['payload'],version=1))
    db.flush()


def invert(db, stack_id, op_id, user_id, client_op_id):
    from .locking import stack_lock
    from .annotations import bump_revision

    with stack_lock(stack_id):
        existing = db.scalar(
            select(AnnotationOp).where(
                AnnotationOp.stack_id == stack_id,
                AnnotationOp.client_op_id == client_op_id,
            )
        )
        if existing:
            return {
                "status": existing.status,
                "op_id": existing.id,
                "result_revision": existing.result_revision,
            }
        op = db.get(AnnotationOp, op_id)
        if (
            not op
            or op.stack_id != stack_id
            or op.user_id != user_id
            or op.status != "applied"
        ):
            raise HTTPException(403, "Only your applied operations can be undone")
        payload = json.loads(op.payload_json)
        if "_before_state" not in payload:
            raise HTTPException(
                409, "Historical operation predates reversible history support"
            )
        before, after = payload["_before_state"], payload["_after_state"]
        current = capture(db, stack_id, after)
        if current != after:
            raise HTTPException(
                409,
                "Affected cells changed after this operation; resolve instead of overwriting newer work",
            )
        restore_state(db, stack_id, before)
        revision = bump_revision(db, stack_id)
        actual_after = capture(db, stack_id, before)
        inverse = AnnotationOp(
            stack_id=stack_id,
            user_id=user_id,
            client_op_id=client_op_id,
            base_revision=revision - 1,
            result_revision=revision,
            op_type="inverse",
            payload_json=json.dumps(
                {
                    "inverse_of": op_id,
                    "_before_state": current,
                    "_after_state": actual_after,
                }
            ),
            status="applied",
        )
        db.add(inverse)
        db.commit()
        return {"status": "applied", "op_id": inverse.id, "result_revision": revision}


def resolve_conflict(db, stack_id, op_id, user_id, choice, expected_revision):
    from .locking import stack_lock
    from .annotations import get_revision, _apply_operation

    with stack_lock(stack_id):
        op = db.get(AnnotationOp, op_id)
        if (
            not op
            or op.stack_id != stack_id
            or op.user_id != user_id
            or op.status != "conflict"
        ):
            raise HTTPException(404)
        current = get_revision(db, stack_id)
        if current != expected_revision:
            raise HTTPException(409, "Project changed while conflict was reviewed")
        if choice == "keep_current":
            op.status = "rejected"
            db.commit()
            return {"status": "rejected"}
        if choice != "apply_proposed":
            raise HTTPException(422, "Invalid resolution")
        payload = {
            k: v
            for k, v in json.loads(op.payload_json).items()
            if not k.startswith("_")
        }
        result = _apply_operation(
            db,
            stack_id=stack_id,
            user_id=user_id,
            client_op_id="resolve-" + op.id,
            base_revision=current,
            op_type=op.op_type,
            payload=payload,
        )
        op.status = "resolved"
        db.commit()
        return result
