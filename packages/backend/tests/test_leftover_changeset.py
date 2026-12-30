"""Duet no longer versions instructions: a leftover `changeset/` folder plays no part in a deploy."""

from __future__ import annotations

from pathlib import Path

import pytest

from duet.core.services.agent_build import find_agent
from duet.core.services.deploy_instructions import _install_project, deploy_agent_environment
from duet.core.services.manifest import Manifest

CLIENT_ROOTS = (".claude", ".codex", ".agents", ".duet")
MODULE = "@Src/instructions/core/modules/module"


def put(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def outputs(ws: Path) -> dict[str, bytes]:
    return {
        p.relative_to(ws).as_posix(): p.read_bytes()
        for name in CLIENT_ROOTS if (ws / name).exists()
        for p in sorted((ws / name).rglob("*")) if p.is_file()
    }


def leave_changesets(src: Path, ws: Path, outside: Path) -> None:
    """Invalid change files, a stray file and a symlink, in every place Duet once read them."""
    bad = "---\ntimezone: MST\naffects: [agents/Role, modules/module, skills/ordinary]\n---\n"
    for root in (src / "instructions/core/changeset", src / "instructions/changeset", ws / "instructions/changeset"):
        put(root / "2026/11/30/1738_Bad.md", bad)
        put(root / "notes.txt", "\xff not a change file")
        try:
            (root / "2026/link").symlink_to(outside, target_is_directory=True)
        except OSError:
            pass


@pytest.mark.parametrize("mode", ["project", "environment"])
def test_leftover_change_files_change_nothing(tmp_path, mode):
    outside = tmp_path / "outside"
    outside.mkdir()
    results = []
    for case in ("clean", "leftover"):
        src, ws = tmp_path / case / "src", tmp_path / case / "ws"
        put(src / "instructions/core/agents/Role.md",
            f'---\nname: Role\nkeep_coding_instructions: true\nmodules: ["{MODULE}"]\n---\nThe prompt.\n')
        put(src / "instructions/core/modules/module/main.md", "---\nread_when: always\n---\nThe module.\n")
        put(src / "ordinary/SKILL.md", "---\nname: ordinary\n---\n# Ordinary\n")
        ws.mkdir(parents=True)
        if case == "leftover":
            leave_changesets(src, ws, outside)
        folders = {"Src": str(src), "Ws": str(ws)}
        spec = find_agent("Role", folders)
        if mode == "project":
            manifest = Manifest(version=4, name="Ws", icon=None, meta=False, skills=["@Src/ordinary"])
            report = _install_project(ws, manifest, None, folders, spec)
        else:
            report = deploy_agent_environment(spec, ws, None, folders, workspace_skills=["@Src/ordinary"])
        assert report["warnings"] == report["errors"] == []
        results.append(outputs(ws))
    assert results[0] == results[1]
    assert all(b"changeset" not in data for data in results[1].values())
