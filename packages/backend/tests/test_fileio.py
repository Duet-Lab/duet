"""Tests for fileio module."""

import json
import os
import stat
from pathlib import Path

import pytest

from duet.core import fileio
from duet.core.fileio import (
    atomic_write,
    atomic_write_json,
    replace_over_read_only,
    rmtree_read_only,
    unlink_read_only,
)


class TestAtomicWrite:
    """Tests for atomic_write (base function)."""

    def test_writes_text_file(self, tmp_path: Path):
        path = tmp_path / "test.md"

        atomic_write(path, "# Hello\n\nContent here.\n")

        assert path.read_text(encoding="utf-8") == "# Hello\n\nContent here.\n"

    def test_creates_parent_directories(self, tmp_path: Path):
        path = tmp_path / "nested" / "dir" / "test.txt"

        atomic_write(path, "data")

        assert path.exists()
        assert path.read_text(encoding="utf-8") == "data"

    def test_overwrites_existing_file(self, tmp_path: Path):
        path = tmp_path / "test.txt"
        path.write_text("old", encoding="utf-8")

        atomic_write(path, "new")

        assert path.read_text(encoding="utf-8") == "new"

    def test_no_leftover_tmp_files(self, tmp_path: Path):
        path = tmp_path / "test.txt"

        atomic_write(path, "data")

        files = list(tmp_path.iterdir())
        assert len(files) == 1
        assert files[0].name == "test.txt"

    def test_preserves_unicode(self, tmp_path: Path):
        path = tmp_path / "test.md"

        atomic_write(path, "Привет 🎯")

        assert path.read_text(encoding="utf-8") == "Привет 🎯"


class TestAtomicWriteJson:
    """Tests for atomic_write_json (JSON convenience wrapper)."""

    def test_writes_json_file(self, tmp_path: Path):
        path = tmp_path / "test.json"
        data = {"key": "value", "number": 42}

        atomic_write_json(path, data)

        result = json.loads(path.read_text(encoding="utf-8"))
        assert result == data

    def test_creates_parent_directories(self, tmp_path: Path):
        path = tmp_path / "nested" / "dir" / "test.json"

        atomic_write_json(path, {"ok": True})

        assert path.exists()

    def test_preserves_unicode(self, tmp_path: Path):
        path = tmp_path / "test.json"

        atomic_write_json(path, {"name": "МетаЛаб", "emoji": "🎯"})

        raw = path.read_text(encoding="utf-8")
        assert "МетаЛаб" in raw
        assert "🎯" in raw

    def test_writes_list(self, tmp_path: Path):
        path = tmp_path / "test.json"
        data = [{"a": 1}, {"b": 2}]

        atomic_write_json(path, data)

        result = json.loads(path.read_text(encoding="utf-8"))
        assert result == data

    def test_trailing_newline(self, tmp_path: Path):
        path = tmp_path / "test.json"

        atomic_write_json(path, {"x": 1})

        raw = path.read_text(encoding="utf-8")
        assert raw.endswith("\n")


def _read_only(path: Path, text: str = "old") -> Path:
    path.write_text(text, encoding="utf-8")
    path.chmod(0o444)
    return path


def _is_read_only(path: Path) -> bool:
    return not path.stat().st_mode & stat.S_IWRITE


@pytest.fixture
def windows(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stand in for Windows: replacing or deleting a read-only file is refused.

    On Windows itself the real calls refuse the same way; this makes the rule
    hold wherever the tests run.
    """
    real_replace, real_unlink = os.replace, os.unlink

    def refuse_read_only(path, dir_fd=None) -> None:
        mode = os.lstat(path) if dir_fd is None else os.lstat(path, dir_fd=dir_fd)
        if not mode.st_mode & stat.S_IWRITE:
            raise PermissionError(13, "Access is denied", str(path))

    def replace(src, dst):
        if os.path.lexists(dst):
            refuse_read_only(dst)
        real_replace(src, dst)

    def unlink(path, *, dir_fd=None):
        refuse_read_only(path, dir_fd)
        real_unlink(path) if dir_fd is None else real_unlink(path, dir_fd=dir_fd)

    monkeypatch.setattr(fileio, "_WINDOWS", True)
    monkeypatch.setattr(os, "replace", replace)
    monkeypatch.setattr(os, "unlink", unlink)


class TestReadOnlyFiles:
    """Replacing and deleting read-only files where the system refuses it."""

    def test_replace_goes_over_a_read_only_file(self, tmp_path: Path, windows) -> None:
        target = _read_only(tmp_path / "SKILL.md")
        new = _read_only(tmp_path / "new.tmp", "new")

        replace_over_read_only(new, target)

        assert target.read_text(encoding="utf-8") == "new"
        assert _is_read_only(target) and not new.exists()

    def test_replace_creates_a_missing_file(self, tmp_path: Path, windows) -> None:
        new = tmp_path / "new.tmp"
        new.write_text("new", encoding="utf-8")

        replace_over_read_only(new, tmp_path / "SKILL.md")

        assert (tmp_path / "SKILL.md").read_text(encoding="utf-8") == "new"

    def test_a_refusal_for_another_reason_stands(
        self, tmp_path: Path, windows, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def in_use(src, dst):
            raise PermissionError(13, "The file is in use", str(dst))

        monkeypatch.setattr(os, "replace", in_use)
        writable = tmp_path / "writable.md"
        writable.write_text("old", encoding="utf-8")
        locked = _read_only(tmp_path / "locked.md")
        new = tmp_path / "new.tmp"
        new.write_text("new", encoding="utf-8")

        for target in (writable, locked):
            with pytest.raises(PermissionError):
                replace_over_read_only(new, target)
            assert target.read_text(encoding="utf-8") == "old"
        assert not _is_read_only(writable)
        assert _is_read_only(locked)  # the attribute is put back

    def test_read_only_is_left_alone_off_windows(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def refuse(src, dst):
            raise PermissionError(13, "Permission denied", str(dst))

        monkeypatch.setattr(fileio, "_WINDOWS", False)
        monkeypatch.setattr(os, "replace", refuse)
        target = _read_only(tmp_path / "SKILL.md")
        new = tmp_path / "new.tmp"
        new.write_text("new", encoding="utf-8")

        with pytest.raises(PermissionError):
            replace_over_read_only(new, target)
        assert _is_read_only(target)

    def test_unlink_removes_a_read_only_file(self, tmp_path: Path, windows) -> None:
        target = _read_only(tmp_path / "agent.md")

        unlink_read_only(target)

        assert not target.exists()

    def test_unlink_of_a_missing_file(self, tmp_path: Path, windows) -> None:
        unlink_read_only(tmp_path / "gone.md", missing_ok=True)
        with pytest.raises(FileNotFoundError):
            unlink_read_only(tmp_path / "gone.md")

    def test_rmtree_removes_a_tree_of_read_only_files(self, tmp_path: Path, windows) -> None:
        skill = tmp_path / "skill"
        (skill / "references").mkdir(parents=True)
        _read_only(skill / "SKILL.md")
        _read_only(skill / "references" / "a.md")

        rmtree_read_only(skill)

        assert not skill.exists()

    def test_rmtree_reports_what_it_cannot_remove(
        self, tmp_path: Path, windows, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def in_use(path, *, dir_fd=None):
            raise PermissionError(13, "The file is in use", str(path))

        skill = tmp_path / "skill"
        skill.mkdir()
        held = _read_only(skill / "SKILL.md")
        monkeypatch.setattr(os, "unlink", in_use)

        rmtree_read_only(skill, ignore_errors=True)
        assert held.exists() and _is_read_only(held)
        with pytest.raises(PermissionError):
            rmtree_read_only(skill)

    def test_rmtree_of_a_missing_tree(self, tmp_path: Path) -> None:
        rmtree_read_only(tmp_path / "gone", ignore_errors=True)
        with pytest.raises(FileNotFoundError):
            rmtree_read_only(tmp_path / "gone")
