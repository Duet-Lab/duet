"""`duet vsix update`: finding the editors, and the failure contract."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from duet import vsix


def make_editor(apps: Path, app: str, name: str, commands: list[str]) -> Path:
    resources = apps / f"{app}.app" / "Contents" / "Resources" / "app"
    (resources / "bin").mkdir(parents=True)
    (resources / "product.json").write_text(json.dumps({"nameLong": name}), encoding="utf-8")
    for command in commands:
        path = resources / "bin" / (command + (".cmd" if sys.platform == "win32" else ""))
        path.write_text("", encoding="utf-8")
        path.chmod(0o755)
    return resources / "bin"


@pytest.mark.skipif(sys.platform == "win32", reason="the bundles here are macOS .app folders")
def test_each_editor_is_found_once_with_its_own_command(tmp_path: Path) -> None:
    apps = tmp_path / "Applications"
    make_editor(apps, "Visual Studio Code", "Visual Studio Code", ["code", "code-tunnel", "copilot-shim"])
    cursor_bin = make_editor(apps, "Cursor", "Cursor", ["code", "cursor", "cursor-tunnel"])
    make_editor(apps, "Not An Editor", "Tool", [])
    links = tmp_path / "bin"
    links.mkdir()
    (links / "cursor").symlink_to(cursor_bin / "cursor")  # The same Cursor, reached through PATH.
    editors = vsix.find_editors(applications=[apps], path=str(links))
    assert [(editor.name, editor.command.name) for editor in editors] == [
        ("Cursor", "cursor"), ("Visual Studio Code", "code")]


def test_without_the_clone_there_is_nothing_to_build(tmp_path: Path) -> None:
    with pytest.raises(vsix.VsixError, match="without its clone"):
        vsix.update(lambda line: None, extension=tmp_path / "packages" / "extension")


def test_the_clone_of_this_command_is_found() -> None:
    manifest = json.loads((vsix.clone_extension() / "package.json").read_text(encoding="utf-8"))
    assert manifest["name"] == "duet"


def test_the_command_keeps_the_json_contract_when_it_fails(tmp_path: Path) -> None:
    env = {**os.environ, "PATH": str(tmp_path), "HOME": str(tmp_path)}
    result = subprocess.run([sys.executable, "-m", "duet", "vsix", "update", "--json"],
                            env=env, capture_output=True, text=True, timeout=60)
    assert result.returncode == 1 and json.loads(result.stdout)["error"]
