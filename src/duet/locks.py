"""Exclusive locks shared by Duet processes on this machine.

The process entry points select a profile. Unit tests of individual services
need no profile and still use the services' own thread locks.
"""

from __future__ import annotations

import errno
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO

_root: Path | None = None
_local = threading.local()


class Busy(TimeoutError):
    """The file was locked for the entire wait."""


class LockAccessError(PermissionError):
    """The client must be able to open the lock, even for a read."""


def configure(data: Path) -> None:
    global _root
    _root = data / ".locks"


def try_lock(handle: BinaryIO, offset: int = 0) -> bool:
    """Try once. Closing the handle releases the lock, even on process exit."""
    try:
        if sys.platform == "win32":
            import msvcrt

            handle.seek(offset)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError as error:
        if error.errno not in (errno.EACCES, errno.EAGAIN):
            raise
        return False


def unlock(handle: BinaryIO, offset: int = 0) -> None:
    """Release the exact byte on Windows, without waiting for handle cleanup."""
    if sys.platform == "win32":
        import msvcrt

        handle.seek(offset)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _acquire(path: Path, timeout: float) -> BinaryIO:
    # The existing lock file is never modified. A sandbox with read
    # access can take the same exclusive lock as a writer.
    try:
        try:
            handle = path.open("rb")
        except FileNotFoundError:
            path.parent.mkdir(exist_ok=True, parents=True)
            handle = path.open("a+b")
    except PermissionError as error:
        raise LockAccessError(
            f"Cannot open {path}. Request access to {path.parent} to read the lock file "
            "or create it if missing. If access is denied, stop and tell the user."
        ) from error
    try:
        deadline = time.monotonic() + timeout
        while not try_lock(handle):
            if timeout >= 0 and time.monotonic() >= deadline:
                raise Busy(f"Timed out waiting for {path.name}.")
            time.sleep(0.025)
        return handle
    except BaseException:
        handle.close()
        raise


@contextmanager
def resource(filename: str, timeout: float = 20):
    """Nested calls on this thread reuse the outer lock. Never remove a lock file."""
    if _root is None:
        yield
        return
    path = _root / filename
    if not hasattr(_local, "held"):
        _local.held = set()
    if path in _local.held:
        yield
        return
    with _acquire(path, timeout) as handle:
        _local.held.add(path)
        try:
            yield
        finally:
            _local.held.remove(path)
            unlock(handle)


class ProcessLock:
    """The first worker takes the file lock and the last one releases it.

    The server already serializes competing threads by tab, ticket and clone.
    Independent threads must not wait for another tab's deploy or Git fetch.
    """

    def __init__(self, name: str):
        self.name = name
        self._guard = threading.Lock()
        self._active = 0
        self._handle: BinaryIO | None = None

    @contextmanager
    def hold(self, timeout: float = 60):
        if _root is None:
            yield
            return
        with self._guard:
            if not self._active:
                self._handle = _acquire(_root / self.name, timeout)
            self._active += 1
        try:
            yield
        finally:
            with self._guard:
                self._active -= 1
                if not self._active:
                    with self._handle as handle:
                        self._handle = None
                        unlock(handle)


deployment = ProcessLock("instructions-deploy.lock")
worktrees = ProcessLock("ticket-worktrees.lock")
