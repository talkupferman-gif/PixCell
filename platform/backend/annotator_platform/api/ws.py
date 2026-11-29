from __future__ import annotations

import asyncio
import json
from collections import defaultdict

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

router = APIRouter()

# stack_id -> set of websockets
_rooms: dict[str, set[WebSocket]] = defaultdict(set)
_presence: dict[str, dict[str, dict]] = defaultdict(dict)


@router.websocket("/ws/stacks/{stack_id}")
async def stack_ws(websocket: WebSocket, stack_id: str):
    from annotator_platform.db.session import SessionLocal
    from annotator_platform.services.auth import GUEST_USERNAME, decode_token
    from annotator_platform.db.models import ProjectMember, SourceStack, User
    from annotator_platform.db.simple_flow import StackTrash
    from sqlalchemy import select

    try:
        token = websocket.query_params.get("token", "")
        user_id = decode_token(token)["sub"]
        with SessionLocal() as db:
            user = db.get(User, user_id)
            stack = db.get(SourceStack, stack_id)
            if (
                not user
                or user.username == GUEST_USERNAME
                or not user.is_active
                or db.get(StackTrash,stack_id)
                or not stack
                or not db.scalar(
                    select(ProjectMember).where(
                        ProjectMember.project_id == stack.project_id,
                        ProjectMember.user_id == user_id,
                    )
                )
            ):
                raise ValueError("Forbidden")
            username = user.username
    except Exception:
        await websocket.close(code=1008)
        return
    await websocket.accept()
    _rooms[stack_id].add(websocket)
    user_key = None
    try:
        while True:
            raw = await websocket.receive_text()
            msg = json.loads(raw)
            typ = msg.get("type")
            if typ == "hello":
                user_key = user_id + ":" + str(id(websocket))
                _presence[stack_id][user_key] = {
                    "username": username,
                    "selection": msg.get("selection"),
                    "plane_id": msg.get("plane_id"),
                }
                await _broadcast(
                    stack_id,
                    {"type": "presence", "users": list(_presence[stack_id].values())},
                    exclude=None,
                )
            elif typ == "presence":
                if user_key:
                    _presence[stack_id][user_key] = {
                        "username": username,
                        "selection": msg.get("selection"),
                        "plane_id": msg.get("plane_id"),
                    }
                    await _broadcast(
                        stack_id,
                        {
                            "type": "presence",
                            "users": list(_presence[stack_id].values()),
                        },
                        exclude=websocket,
                    )
            elif typ == "op_applied":
                pass  # only server-committed operations are broadcast
            elif typ == "ping":
                await websocket.send_text(json.dumps({"type": "pong"}))
    except WebSocketDisconnect:
        pass
    finally:
        _rooms[stack_id].discard(websocket)
        if user_key and user_key in _presence[stack_id]:
            del _presence[stack_id][user_key]
            await _broadcast(
                stack_id,
                {"type": "presence", "users": list(_presence[stack_id].values())},
                exclude=None,
            )


async def _broadcast(stack_id: str, msg: dict, exclude: WebSocket | None) -> None:
    data = json.dumps(msg)
    dead = []
    for ws in list(_rooms[stack_id]):
        if ws is exclude:
            continue
        try:
            await ws.send_text(data)
        except Exception:
            dead.append(ws)
    for ws in dead:
        _rooms[stack_id].discard(ws)


def notify_op_sync(stack_id: str, payload: dict) -> None:
    """Best-effort notify from sync contexts."""
    try:
        loop = asyncio.get_event_loop()
        if loop.is_running():
            asyncio.create_task(_broadcast(stack_id, payload, None))
    except Exception:
        pass
