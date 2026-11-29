from contextlib import contextmanager
from annotator_platform.config import get_settings


@contextmanager
def stack_lock(stack_id):
    import os
    import hashlib

    folder = get_settings().storage_root / "locks"
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / (hashlib.sha256(stack_id.encode()).hexdigest() + ".lock")).open(
        "a+b"
    ) as handle:
        if os.name == "nt":
            import msvcrt
            if handle.tell() == 0:
                handle.write(b"0"); handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            if os.name == "nt":
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle, fcntl.LOCK_UN)
