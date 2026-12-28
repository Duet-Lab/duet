"""`duet host update`: the parts that don't need a real build of Duet Host."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from duet import host


def make_app(folder: Path, marker: str) -> Path:
    (folder / "Contents").mkdir(parents=True)
    (folder / "Contents" / "marker").write_text(marker, encoding="utf-8")
    return folder


def copy(src: Path, dst: Path) -> None:
    shutil.copytree(src, dst)


def test_the_new_app_replaces_the_installed_one(tmp_path: Path) -> None:
    built = make_app(tmp_path / "dist" / "Duet.app", "new")
    target = make_app(tmp_path / "Applications" / "Duet.app", "old")
    host.replace_tree(built, target, copy)
    assert (target / "Contents" / "marker").read_text(encoding="utf-8") == "new"
    assert sorted(p.name for p in target.parent.iterdir()) == ["Duet.app"]


def test_a_failed_swap_puts_the_installed_app_back(tmp_path: Path, monkeypatch) -> None:
    built = make_app(tmp_path / "dist" / "Duet.app", "new")
    target = make_app(tmp_path / "Applications" / "Duet.app", "old")
    real_rename = Path.rename

    def refuse_the_new_one(self, other):
        if self.name == "Duet.app.new":
            raise OSError("busy")
        return real_rename(self, other)

    monkeypatch.setattr(Path, "rename", refuse_the_new_one)
    with pytest.raises(OSError):
        host.replace_tree(built, target, copy)
    assert (target / "Contents" / "marker").read_text(encoding="utf-8") == "old"


def test_the_newest_unpacked_build_is_the_one_installed(tmp_path: Path) -> None:
    older = make_app(tmp_path / "mac" / "Duet.app", "x64")
    time.sleep(0.01)
    newer = make_app(tmp_path / "mac-arm64" / "Duet.app", "arm64")
    os.utime(older, (time.time() - 100, time.time() - 100))
    assert host._built_app(tmp_path) == newer
    with pytest.raises(host.HostError, match="no Duet.app"):
        host._built_app(tmp_path / "empty")


def test_without_the_clone_there_is_nothing_to_build(tmp_path: Path) -> None:
    with pytest.raises(host.HostError, match="without its clone"):
        host.update(lambda line: None, host=tmp_path / "packages" / "host")


def test_the_clone_of_this_command_is_found() -> None:
    assert (host.clone_host() / "package.json").is_file()
    assert json.loads((host.clone_host() / "package.json").read_text(encoding="utf-8"))["name"] == "duet-host"


def test_the_command_keeps_the_json_contract_when_it_fails(tmp_path: Path) -> None:
    env = {**os.environ, "PATH": str(tmp_path)}  # No npm: the build can't start.
    result = subprocess.run([sys.executable, "-m", "duet", "host", "update", "--json"],
                            env=env, capture_output=True, text=True, timeout=60)
    assert result.returncode == 1 and "npm is not on PATH" in json.loads(result.stdout)["error"]
