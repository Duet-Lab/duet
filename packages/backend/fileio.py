"""File I/O utilities for Duet backend."""

import json
import os
import shutil
import stat
import sys
from pathlib import Path

# Windows refuses to replace or delete a file that has the read-only attribute;
# POSIX lets the directory decide. A module constant, so a test can stand in
# for Windows.
_WINDOWS = os.name == "nt"


def atomic_write(path: Path, content: str) -> None:
    """Write file atomically via .new → rename → cleanup .old.

    File watchers never see half-written files.

    Args:
        path: Target file path.
        content: Text content to write.
    """
    path.parent.mkdir(parents=True, exist_ok=True)

    new_path = path.with_suffix(path.suffix + ".new")
    old_path = path.with_suffix(path.suffix + ".old")

    # Write to .new
    new_path.write_text(content, encoding="utf-8")

    # Rename current → .old (if exists)
    if path.exists():
        path.rename(old_path)

    # Rename .new → target
    new_path.rename(path)

    # Cleanup .old
    if old_path.exists():
        old_path.unlink()


def atomic_write_json(path: Path, data: dict | list) -> None:
    """Write JSON file atomically.

    Convenience wrapper over atomic_write with JSON serialization.
    """
    atomic_write(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def replace_file(path: Path, content: str) -> None:
    """Replace a file in one step: a reader sees the old file or the new one, never neither.

    Unlike `atomic_write`, it never creates a missing folder: when the folder is
    gone, it has moved, and a new one in its place would be a second copy.
    Text is written as given, without translating line endings.
    """
    temp = path.with_name(f".{path.name}.tmp")
    try:
        temp.write_bytes(content.encode("utf-8"))
        os.replace(temp, path)
    except OSError:
        temp.unlink(missing_ok=True)
        raise


# === Read-only files ===
#
# Duet marks the files it manages read-only, and a ticket's `INDEX.md` may be
# read-only too. On POSIX that never stops a replace or a delete, because the
# directory governs both. On Windows the read-only attribute refuses both, so
# the three functions below clear it on the one file in the way and try again.
# Elsewhere they are the plain `os` and `shutil` calls.


def _clear_read_only(path: str | os.PathLike) -> bool:
    """Make a read-only file writable on Windows. True if the attribute was cleared.

    False everywhere else, and for a file that was writable already: then the
    refusal has another cause, and the caller's error stands.
    """
    if not _WINDOWS:
        return False
    try:
        mode = os.lstat(path).st_mode
        if stat.S_ISLNK(mode) or mode & stat.S_IWRITE:
            return False
        os.chmod(path, stat.S_IMODE(mode) | stat.S_IWRITE)
    except OSError:
        return False
    return True


def _restore_read_only(path: str | os.PathLike) -> None:
    """Put the attribute back on a file that could not be replaced or deleted after all."""
    try:
        os.chmod(path, stat.S_IMODE(os.lstat(path).st_mode) & ~stat.S_IWRITE)
    except OSError:
        pass


def replace_over_read_only(src: str | os.PathLike, dst: str | os.PathLike) -> None:
    """`os.replace`, also when `dst` is a read-only file on Windows.

    The file that arrives keeps the mode of `src`, so a caller that wants the
    result read-only sets that on `src` first.
    """
    try:
        os.replace(src, dst)
    except PermissionError:
        if not _clear_read_only(dst):
            raise
        try:
            os.replace(src, dst)
        except OSError:
            _restore_read_only(dst)
            raise


def unlink_read_only(path: str | os.PathLike, missing_ok: bool = False) -> None:
    """`os.unlink`, also for a read-only file on Windows."""
    try:
        os.unlink(path)
    except FileNotFoundError:
        if not missing_ok:
            raise
    except PermissionError:
        if not _clear_read_only(path):
            raise
        try:
            os.unlink(path)
        except OSError:
            _restore_read_only(path)
            raise


def rmtree_read_only(path: str | os.PathLike, ignore_errors: bool = False) -> None:
    """`shutil.rmtree`, also for a tree that holds read-only files on Windows.

    With `ignore_errors`, what can't be removed is left in place, as
    `shutil.rmtree(ignore_errors=True)` leaves it.
    """
    def retry(func, entry, exc: BaseException) -> None:
        if isinstance(exc, PermissionError) and _clear_read_only(entry):
            try:
                func(entry)
                return
            except OSError as again:
                _restore_read_only(entry)
                exc = again
        if not ignore_errors:
            raise exc

    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=retry)
    else:  # `onexc` is new in Python 3.12; Host supports 3.10+
        shutil.rmtree(path, onerror=lambda func, entry, info: retry(func, entry, info[1]))
