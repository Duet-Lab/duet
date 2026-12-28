"""One running backend per DuetData, for as long as it runs.

The server holds an operating-system lock on `DuetData/.locks/server.lock` from
start to exit, so a second server of the same DuetData — on another port after
the config changed, say — refuses to start instead of sharing the folder with
the first. The lock goes away with the process, however it ends. The file
records the holder's pid and port for whoever finds the lock taken.

The lock sits on one byte far past the record: on Windows a locked range
can't be read, and the record must stay readable. The `duet` command reads it
with the same convention (`src/duet/backend.py`).
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import BinaryIO

LOCK_OFFSET = 1 << 20
_held: BinaryIO | None = None


class AlreadyRunning(Exception):
    """Another backend of this DuetData holds the lock."""


def lock_path(duet_data: Path) -> Path:
    return duet_data / ".locks" / "server.lock"


def hold(duet_data: Path, port: int) -> None:
    """Take the DuetData for this process, or raise `AlreadyRunning` naming the holder."""
    global _held
    path = lock_path(duet_data)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "a+b")
    if not _try_lock(handle):
        handle.seek(0)
        record = handle.read(4096).decode("utf-8", errors="replace").strip()
        handle.close()
        raise AlreadyRunning(f"another backend of {duet_data} is running: {record or 'unknown process'}")
    handle.seek(0)
    handle.truncate()
    handle.write(json.dumps({"pid": os.getpid(), "port": port}).encode("utf-8"))
    handle.flush()
    _held = handle  # Kept open, and so locked, until the process exits.


if sys.platform == "win32":
    import msvcrt

    def _try_lock(handle: BinaryIO) -> bool:
        handle.seek(LOCK_OFFSET)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False

else:
    import fcntl

    def _try_lock(handle: BinaryIO) -> bool:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            return False
