"""Short-lived, single-use browser grants issued by the pilot's SSH owner."""

import hashlib
import re
import secrets
import time

from annotator_platform.config import get_settings


def _directory():
    return get_settings().storage_path("ssh-login")


def _path(code):
    return _directory() / hashlib.sha256(code.encode("ascii")).hexdigest()


def issue(user_id):
    directory = _directory()
    shared = get_settings().storage.six_folder_layout
    directory.mkdir(mode=0o770 if shared else 0o700, parents=True, exist_ok=True)
    now = time.time()
    for item in directory.iterdir():
        if item.is_file():
            try:
                if now - item.stat().st_mtime > 120:
                    item.unlink()
            except FileNotFoundError:
                pass
    code = secrets.token_urlsafe(32)
    with _path(code).open("x", encoding="ascii") as grant:
        grant.write(user_id)
        if shared:
            import os
            os.fchmod(grant.fileno(), 0o640)
    return code


def redeem(code):
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", code):
        return None
    path = _path(code)
    try:
        with path.open(encoding="ascii") as grant:
            user_id = grant.read(64)
        age = time.time() - path.stat().st_mtime
        # Only the request that removes the grant can create a session.
        path.unlink()
    except FileNotFoundError:
        return None
    return user_id if -5 <= age <= 120 else None
