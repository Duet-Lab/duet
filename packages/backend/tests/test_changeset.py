"""Change files: versions in the banners, and errors that stop the deploy.

Unit tests of `services/changeset.py`, then deploys in both modes.
"""

from __future__ import annotations

import json
import os
import stat
import unicodedata
from pathlib import Path

import pytest

import services.deploy_instructions as deploy_module
from services.agent_templates import AgentDeployError
from services.changeset import CHANGESET_DIR, read_versions
from services.deploy_instructions import deploy_instructions
from services.manifest import Manifest, read_manifest

VANCOUVER = "America/Vancouver"


def put(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def change(ws: Path, version: str, *affects: str, timezone: str = VANCOUVER) -> Path:
    entries = "".join(f"  - {name}\n" for name in affects)
    return put(
        ws / CHANGESET_DIR / f"{version}.md",
        f"---\ntimezone: {timezone}\naffects:\n{entries}---\n\n# A change\n",
    )


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    folder = tmp_path / "workspace"
    folder.mkdir()
    return folder


# --- versions -----------------------------------------------------------------

def test_no_changeset_means_no_versions(ws):
    assert read_versions(ws, "Ws").agent("Role") is None
    (ws / CHANGESET_DIR).mkdir(parents=True)
    assert read_versions(ws, "Ws").skill("boot") is None


def test_each_entity_has_its_own_version(ws):
    change(ws, "2026/11/29/0900_First", "agents/Role", "skills/boot")
    change(ws, "2026/11/30/1000_Module", "skills/boot/reboot")
    change(ws, "2026/11/30/1100_Other", "skills/boot-extra", "agents/Role2")
    versions = read_versions(ws, "Ws")
    assert versions.agent("Role") == "2026/11/29/0900_First"
    assert versions.skill("boot") == "2026/11/30/1000_Module"
    assert versions.skill("boot-extra") == "2026/11/30/1100_Other"
    assert versions.skill("Role") is None
    assert versions.agent("boot") is None
    assert versions.skill("reboot") is None


def test_same_minute_is_ordered_by_path(ws):
    for name in ("RebootCommand", "Changesets", "GitOnlyWithPermission"):
        change(ws, f"2026/11/30/1738_{name}", "skills/boot")
    assert read_versions(ws, "Ws").skill("boot") == "2026/11/30/1738_RebootCommand"


def test_files_from_different_time_zones_are_ordered_by_moment(ws):
    # 18:00 in Moscow is 07:00 in Vancouver, so the later path is the older file.
    change(ws, "2026/11/30/1800_BeforeMove", "agents/Role", timezone="Europe/Moscow")
    change(ws, "2026/11/30/0900_AfterMove", "agents/Role")
    assert read_versions(ws, "Ws").agent("Role") == "2026/11/30/0900_AfterMove"


def test_names_match_in_any_unicode_form_and_case(ws):
    change(ws, "2026/11/30/0900_Name", "agents/" + unicodedata.normalize("NFD", "Йод"))
    assert read_versions(ws, "Ws").agent(unicodedata.normalize("NFC", "йод")) == "2026/11/30/0900_Name"


def test_service_files_are_skipped(ws):
    change(ws, "2026/11/30/0900_Change", "agents/Role")
    names = [".DS_Store", "2026/.DS_Store", ".tmp/draft.md", "desktop.ini"]
    if os.name != "nt":  # a macOS folder icon; Windows can't hold a name with `\r`
        names.append("Icon\r")
    for name in names:
        put(ws / CHANGESET_DIR / name, "service")
    assert read_versions(ws, "Ws").agent("Role") == "2026/11/30/0900_Change"


# --- errors -------------------------------------------------------------------

@pytest.mark.parametrize("rel", [
    "1738_Change.md",
    "2026/11/1738_Change.md",
    "2026/11/30/more/1738_Change.md",
    "2026/11/30/1738-Change.md",
    "2026/11/30/1738_change.md",
    "2026/11/30/1738_Change (1).md",
    "2026/11/30/1738_Изменение.md",
    "2026/11/30/1738_Change.txt",
    "2026/11/30/1738_Change",
])
def test_bad_path(ws, rel):
    put(ws / CHANGESET_DIR / rel, f"---\ntimezone: {VANCOUVER}\naffects: [agents/Role]\n---\n")
    with pytest.raises(AgentDeployError) as error:
        read_versions(ws, "Ws")
    assert f"@Ws/{CHANGESET_DIR}/{rel}: expected a change file at" in str(error.value)


@pytest.mark.parametrize("version", [
    "2026/02/30/1200_Change", "2026/13/01/1200_Change", "2026/11/30/2400_Change",
    "2026/11/30/1260_Change", "0000/01/01/0000_Change",
])
def test_impossible_date_or_time(ws, version):
    change(ws, version, "agents/Role")
    with pytest.raises(AgentDeployError, match="invalid date or time"):
        read_versions(ws, "Ws")


@pytest.mark.parametrize("text, reason", [
    ("# No frontmatter\n", "'timezone' must be"),
    ("---\naffects: [agents/Role]\n---\n", "'timezone' must be"),
    ("---\ntimezone: MST\naffects: [agents/Role]\n---\n", "'timezone' must be"),
    ("---\ntimezone: -7\naffects: [agents/Role]\n---\n", "'timezone' must be"),
    ("---\ntimezone: America/Nowhere\naffects: [agents/Role]\n---\n", "unknown 'timezone'"),
    ("---\ntimezone: ../../etc/passwd\naffects: [agents/Role]\n---\n", "unknown 'timezone'"),
    ("---\ntimezone: America/Vancouver\n", "unclosed frontmatter"),
    ("---\ntimezone: [\n---\n", "invalid YAML frontmatter"),
    ("---\n- a list\n---\n", "must be a mapping"),
])
def test_bad_frontmatter(ws, text, reason):
    put(ws / CHANGESET_DIR / "2026/11/30/1738_Change.md", text)
    with pytest.raises(AgentDeployError, match=reason):
        read_versions(ws, "Ws")


@pytest.mark.parametrize("affects", [
    "", "[]", "agents/Role", "{agents/Role: 1}", "[1]", "[null]", "[[agents/Role]]",
    "[agents]", "[agents/]", "[agents/Role/part]", "[agents/Role.md]",
    "[skills]", "[skills//reboot]", "[skills/boot/]", "[skills/boot/reboot.md]",
    "[skills/boot/scripts/run]", "[skills/..]", "['agents/ Role']",
    "[Role]", "[modules/reboot]", "[Agents/Role]", "[/agents/Role]",
    "[agents/Role, oops]",
])
def test_bad_affects(ws, affects):
    put(ws / CHANGESET_DIR / "2026/11/30/1738_Change.md",
        f"---\ntimezone: {VANCOUVER}\naffects: {affects}\n---\n")
    with pytest.raises(AgentDeployError, match="'affects'"):
        read_versions(ws, "Ws")


def test_not_utf8(ws):
    change(ws, "2026/11/30/1738_Change", "agents/Role").write_bytes(b"\xff\xfe")
    with pytest.raises(AgentDeployError, match="cannot read the change file"):
        read_versions(ws, "Ws")


@pytest.mark.parametrize("rel", ["", "2026", "2026/11/30/1738_Change.md"])
def test_symlinks_are_errors(ws, tmp_path, rel):
    outside = tmp_path / "outside"
    target = change(outside, "2026/11/30/1738_Change", "agents/Role")
    source = outside / CHANGESET_DIR / rel
    link = ws / CHANGESET_DIR / rel
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(source, target_is_directory=source.is_dir())
    assert target.is_file()
    with pytest.raises(AgentDeployError, match="symlink"):
        read_versions(ws, "Ws")


def test_changeset_that_is_a_file(ws):
    put(ws / CHANGESET_DIR, "not a folder")
    with pytest.raises(AgentDeployError, match="expected a directory"):
        read_versions(ws, "Ws")


@pytest.mark.skipif(os.name == "nt" or not hasattr(os, "geteuid") or os.geteuid() == 0,
                    reason="needs enforced POSIX permissions")
def test_unreadable_folder(ws):
    change(ws, "2026/11/30/1738_Change", "agents/Role")
    folder = ws / CHANGESET_DIR / "2026/11"
    folder.chmod(0)
    try:
        with pytest.raises(AgentDeployError, match="cannot read the changeset"):
            read_versions(ws, "Ws")
    finally:
        folder.chmod(0o755)


# --- deploy -------------------------------------------------------------------

PROMPTS = (".claude/agents/Role.md", ".codex/duet-instructions.md", ".agents/agents/Role/agent.md")
BOOTS = (".claude/skills/boot/SKILL.md", ".agents/skills/boot/SKILL.md")
ORDINARY = (".claude/skills/ordinary/SKILL.md", ".agents/skills/ordinary/SKILL.md")
MODULES = (".claude/skills/boot/references/module.md", ".agents/skills/boot/references/module.md")


@pytest.fixture(params=["legacy", "agent"])
def lab(request, ws, tmp_path):
    """A workspace `Ws` with the prompt `Role` and the skills `boot` and `ordinary`."""
    src = tmp_path / "src"
    put(src / "role.md", "---\nname: Role\n---\n\nThe prompt.\n")
    put(src / "ordinary/SKILL.md", "---\nname: ordinary\n---\n# Ordinary\n")
    if request.param == "legacy":
        put(src / "boot/SKILL.md", "---\nname: boot\n---\n# Boot\n")
        put(src / "boot/references/module.md", "The module.\n")
        manifest = Manifest(
            version=4, name="Ws", icon=None, meta=False,
            skills=["@Src/boot", "@Src/ordinary"], system_prompt="@Src/role.md",
        )
    else:
        put(src / "boot.md", "---\nname: boot\ndescription: Start here\n---\n# Boot\n")
        put(src / "module/main.md", "---\nread_when: always\n---\nThe module.\n")
        put(ws / "INDEX.md", "---\nname: Role\n---\n")
        put(ws / "context.json", json.dumps({"version": 4, "workspace_type": "agent", "agent": {
            "name": "Role", "workspace": "@Role", "sysprompt": "@Src/role.md",
            "boot-skill": {"path": "@Src/boot.md", "modules": ["@Src/module"]},
            "skills": ["@Src/ordinary"],
        }}))
        manifest = read_manifest(ws)
    assert manifest.deploy_mode == request.param

    def run() -> dict:
        current = read_manifest(ws) if request.param == "agent" else manifest
        return deploy_instructions(ws, current, None, {"Src": str(src), current.name: str(ws)})
    return ws, src, run


def banner(ws: Path, rel: str) -> str:
    lines = (ws / rel).read_text(encoding="utf-8").splitlines()
    return next(line for line in lines if line.startswith("<!-- AUTO-GENERATED by Duet from "))


def snapshot(ws: Path) -> dict:
    return {
        p.relative_to(ws).as_posix(): (stat.S_IMODE(p.stat().st_mode), p.stat().st_mtime_ns, p.stat().st_ino,
                                 p.read_bytes() if p.is_file() else None)
        for root in (".claude", ".codex", ".agents") for p in (ws / root).rglob("*")
    }


def test_deploy_without_change_files_keeps_the_plain_banner(lab):
    ws, _, run = lab
    run()
    for rel in (*PROMPTS, *BOOTS, *ORDINARY):
        assert banner(ws, rel).endswith(" — edit the source, not this file -->")


def test_deploy_puts_each_version_in_its_banner(lab):
    ws, _, run = lab
    change(ws, "2026/11/30/1550_Prompt", "agents/Role", "skills/boot")
    change(ws, "2026/11/30/1738_Module", "skills/boot/module")
    report = run()
    assert report["warnings"] == report["errors"] == []
    for rel in PROMPTS:
        assert banner(ws, rel) == (
            "<!-- AUTO-GENERATED by Duet from @Src/role.md — edit the source, not this file; "
            "changeset: 2026/11/30/1550_Prompt -->"
        )
    for rel in BOOTS:
        assert banner(ws, rel).endswith("not this file; changeset: 2026/11/30/1738_Module -->")
    for rel in ORDINARY:
        assert banner(ws, rel).endswith("not this file -->")
    for rel in MODULES:
        assert "changeset:" not in (ws / rel).read_text(encoding="utf-8")


def test_repeated_deploy_rewrites_nothing(lab):
    ws, _, run = lab
    change(ws, "2026/11/30/1550_Prompt", "agents/Role", "skills/boot")
    run()
    before = snapshot(ws)
    run()
    assert snapshot(ws) == before


def test_change_file_rewrites_only_what_it_affects(lab):
    ws, _, run = lab
    change(ws, "2026/11/30/1550_Prompt", "agents/Role", "skills/boot")
    run()
    before = snapshot(ws)
    change(ws, "2026/11/30/1738_Module", "skills/boot/module")
    run()
    after = snapshot(ws)
    files = {rel for rel, entry in after.items() if entry[3] is not None}
    assert {rel for rel in files if after[rel] != before.get(rel)} == set(BOOTS)


def test_version_depends_only_on_the_files_that_are_there(lab):
    ws, _, run = lab
    first = change(ws, "2026/11/30/1550_First", "agents/Role")
    last = change(ws, "2026/11/30/1738_Last", "agents/Role")
    run()
    last.unlink()
    run()
    assert banner(ws, PROMPTS[0]).endswith("changeset: 2026/11/30/1550_First -->")
    first.unlink()
    run()
    assert "changeset:" not in banner(ws, PROMPTS[0])


def test_bad_change_file_stops_the_deploy_before_any_write(lab):
    ws, src, run = lab
    bad = change(ws, "2026/11/30/1738_Bad", "agents/Role", timezone="MST")
    with pytest.raises(AgentDeployError, match="1738_Bad.md"):
        run()
    assert not any((ws / root).exists() for root in (".claude", ".codex", ".agents"))

    bad.unlink()
    run()
    before = snapshot(ws)
    put(src / "role.md", "---\nname: Role\n---\n\nA new prompt.\n")
    put(src / "ordinary/SKILL.md", "---\nname: ordinary\n---\n# New\n")
    change(ws, "2020/01/01/0000_OldAndUnrelated", "agents/Gone", timezone="MST")
    with pytest.raises(AgentDeployError):
        run()
    assert snapshot(ws) == before


def test_change_file_added_during_the_deploy_is_not_the_version(lab, monkeypatch):
    ws, _, run = lab
    change(ws, "2026/11/30/1550_Before", "agents/Role")

    def read_then_add(*args):
        versions = read_versions(*args)
        change(ws, "2026/11/30/1738_During", "agents/Role")
        return versions

    monkeypatch.setattr(deploy_module, "read_versions", read_then_add)
    run()
    assert banner(ws, PROMPTS[0]).endswith("changeset: 2026/11/30/1550_Before -->")


def test_versioned_agent_is_still_recognized_as_generated(lab):
    ws, src, run = lab
    change(ws, "2026/11/30/1550_Prompt", "agents/Role")
    run()
    put(src / "role.md", "---\nname: NewRole\n---\n\nThe prompt.\n")
    if (ws / "context.json").is_file():
        data = json.loads((ws / "context.json").read_text(encoding="utf-8"))
        data["agent"].update(name="NewRole", workspace="@NewRole")
        put(ws / "INDEX.md", "---\nname: NewRole\n---\n")
        put(ws / "context.json", json.dumps(data))
    run()
    retired = (ws / PROMPTS[0]).read_text(encoding="utf-8")
    assert "duet-retired:" in retired
    assert banner(ws, PROMPTS[0]).endswith("changeset: 2026/11/30/1550_Prompt -->")
    assert "changeset:" not in banner(ws, ".claude/agents/NewRole.md")
    assert not (ws / PROMPTS[2]).exists()
    assert not list(ws.rglob("*.bak"))
