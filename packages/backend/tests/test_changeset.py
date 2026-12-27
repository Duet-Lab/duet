"""Change files: versions in the banners, and errors that stop the deploy.

Unit tests of `services/changeset.py`, then deploys in project-folder and
isolated agent-environment modes. A project folder keeps its agent's modules
in `.duet/modules/`; an agent environment shares them in the machine's module
root, one copy per source.
"""

from __future__ import annotations

import os
import stat
import unicodedata
from pathlib import Path

import pytest

import services.deploy_instructions as deploy_module
from services.agent_build import _module_key, find_agent
from services.agent_templates import AgentDeployError
from services.changeset import BUNDLE_CHANGESET_DIR, CHANGESET_DIR, read_bundle_versions, read_versions
from services.deploy_instructions import _install_project, deploy_agent_environment
from services.manifest import Manifest

VANCOUVER = "America/Vancouver"


def put(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def change(ws: Path, version: str, *affects: str, timezone: str = VANCOUVER, bundle: bool = False) -> Path:
    entries = "".join(f"  - {name}\n" for name in affects)
    cs_dir = BUNDLE_CHANGESET_DIR if bundle else CHANGESET_DIR
    return put(
        ws / cs_dir / f"{version}.md",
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
    assert read_versions(ws, "Ws").module("reboot") is None


def test_each_entity_has_its_own_version(ws):
    change(ws, "2026/11/29/0900_First", "agents/Role", "skills/boot")
    change(ws, "2026/11/30/1000_Module", "skills/boot/reboot")
    change(ws, "2026/11/30/1100_Other", "skills/boot-extra", "agents/Role2", "modules/plan")
    versions = read_versions(ws, "Ws")
    assert versions.agent("Role") == "2026/11/29/0900_First"
    assert versions.skill("boot") == "2026/11/30/1000_Module"
    assert versions.module("reboot") == "2026/11/30/1000_Module"
    assert versions.module("plan") == "2026/11/30/1100_Other"
    assert versions.skill("boot-extra") == "2026/11/30/1100_Other"
    assert versions.skill("Role") is None
    assert versions.agent("boot") is None
    assert versions.skill("reboot") is None


def test_bundle_changeset_merges_with_project_changeset(ws, tmp_path):
    bundle = tmp_path / "bundle"
    change(ws, "2026/11/29/0900_Proj", "agents/Role", "modules/mod")
    change(bundle, "2026/11/30/1000_Bundle", "modules/mod", bundle=True)
    versions = read_versions(ws, "Ws").merge(read_bundle_versions(bundle, "@Ws/instructions/core"))
    assert versions.agent("Role") == "2026/11/29/0900_Proj"
    assert versions.module("mod") == "2026/11/30/1000_Bundle"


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
    "[modules]", "[modules/]", "[modules/reboot/part]", "[modules/reboot.md]",
    "[skills]", "[skills//reboot]", "[skills/boot/]", "[skills/boot/reboot.md]",
    "[skills/boot/scripts/run]", "[skills/..]", "['agents/ Role']",
    "[Role]", "[Agents/Role]", "[/agents/Role]",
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
ORDINARY = (".claude/skills/ordinary/SKILL.md", ".agents/skills/ordinary/SKILL.md")
CLIENT_ROOTS = (".claude", ".codex", ".agents", ".duet")


@pytest.fixture(params=["project", "environment"])
def lab(request, ws, tmp_path):
    """A bundle `@Src/instructions/core` with agent `Role` + module `module`, plus skill `ordinary`.

    Returns `(ws, src, bundle, state, run, module)`: `module` is the folder the
    module is installed in, which depends on the mode.
    """
    src = tmp_path / "src"
    bundle = src / "instructions/core"
    shared_root = tmp_path / "modules"
    put(
        bundle / "agents/Role.md",
        '---\nname: Role\nicon: 🤖\ndescription: Role\nmodules:\n  - "@Src/instructions/core/modules/module"\n---\n\nThe prompt.\n',
    )
    put(bundle / "modules/module/main.md", "---\nread_when: always\n---\nThe module.\n")
    put(bundle / "modules/module/references/extra.md", "Extra.\n")
    put(src / "ordinary/SKILL.md", "---\nname: ordinary\n---\n# Ordinary\n")
    folders = {"Src": str(src), "Ws": str(ws)}
    state = {"agent": "Role"}

    def run() -> dict:
        spec = find_agent(state["agent"], folders)
        if request.param == "project":
            manifest = Manifest(version=4, name="Ws", icon=None, meta=False, skills=["@Src/ordinary"])
            return _install_project(ws, manifest, None, folders, spec)
        return deploy_agent_environment(
            spec,
            ws,
            None,
            folders,
            shared_root=shared_root,
            workspace_skills=["@Src/ordinary"],
        )

    if request.param == "project":
        module = ws / ".duet/modules/module"
    else:
        module = shared_root / _module_key("@Src/instructions/core/modules/module") / "module"
    return ws, src, bundle, state, run, module


def banner(path: Path) -> str:
    lines = path.read_text(encoding="utf-8").splitlines()
    return next(line for line in lines if line.startswith("<!-- AUTO-GENERATED by Duet from "))


def snapshot(ws: Path) -> dict:
    """Every file and folder a deploy may write: the client folders of `ws` and the shared module root."""
    roots = [ws / name for name in CLIENT_ROOTS] + [ws.parent / "modules"]
    return {
        p.relative_to(ws.parent).as_posix(): (
            stat.S_IMODE(p.stat().st_mode),
            p.stat().st_mtime_ns,
            p.stat().st_ino,
            p.read_bytes() if p.is_file() else None,
        )
        for root in roots
        if root.exists()
        for p in root.rglob("*")
    }


def test_deploy_without_change_files_keeps_the_plain_banner(lab):
    ws, _, _, _, run, module = lab
    run()
    for path in (*(ws / rel for rel in (*PROMPTS, *ORDINARY)), module / "SKILL.md"):
        assert banner(path).endswith(" — edit the source, not this file -->")


def test_deploy_puts_each_version_in_its_banner(lab):
    ws, _, bundle, _, run, module = lab
    change(bundle, "2026/11/30/1550_Prompt", "agents/Role", bundle=True)
    change(bundle, "2026/11/30/1738_Module", "modules/module", bundle=True)
    report = run()
    assert report["warnings"] == report["errors"] == []
    for rel in PROMPTS:
        assert banner(ws / rel) == (
            "<!-- AUTO-GENERATED by Duet from @Src/instructions/core/agents/Role.md — edit the source, not this file; "
            "changeset: 2026/11/30/1550_Prompt -->"
        )
    assert banner(module / "SKILL.md").endswith("not this file; changeset: 2026/11/30/1738_Module -->")
    for rel in ORDINARY:
        assert banner(ws / rel).endswith("not this file -->")
    assert "changeset:" not in (module / "references/extra.md").read_text(encoding="utf-8")


def test_repeated_deploy_rewrites_nothing(lab):
    ws, _, bundle, _, run, _ = lab
    change(bundle, "2026/11/30/1550_Prompt", "agents/Role", "modules/module", bundle=True)
    run()
    before = snapshot(ws)
    run()
    assert snapshot(ws) == before


def test_change_file_rewrites_only_what_it_affects(lab):
    ws, _, bundle, _, run, module = lab
    change(bundle, "2026/11/30/1550_Prompt", "agents/Role", bundle=True)
    run()
    before = snapshot(ws)
    change(bundle, "2026/11/30/1738_Module", "modules/module", bundle=True)
    run()
    after = snapshot(ws)
    files = {rel for rel, entry in after.items() if entry[3] is not None}
    assert {rel for rel in files if after[rel] != before.get(rel)} == {
        (module / "SKILL.md").relative_to(ws.parent).as_posix()
    }


def test_version_depends_only_on_the_files_that_are_there(lab):
    ws, _, bundle, _, run, _ = lab
    first = change(bundle, "2026/11/30/1550_First", "agents/Role", bundle=True)
    last = change(bundle, "2026/11/30/1738_Last", "agents/Role", bundle=True)
    run()
    last.unlink()
    run()
    assert banner(ws / PROMPTS[0]).endswith("changeset: 2026/11/30/1550_First -->")
    first.unlink()
    run()
    assert "changeset:" not in banner(ws / PROMPTS[0])


def test_bad_change_file_stops_the_deploy_before_any_write(lab):
    ws, src, bundle, _, run, _ = lab
    bad = change(bundle, "2026/11/30/1738_Bad", "agents/Role", timezone="MST", bundle=True)
    with pytest.raises(AgentDeployError, match="1738_Bad.md"):
        run()
    assert snapshot(ws) == {}

    bad.unlink()
    run()
    before = snapshot(ws)
    put(
        bundle / "agents/Role.md",
        '---\nname: Role\nicon: 🤖\ndescription: Role\nmodules:\n  - "@Src/instructions/core/modules/module"\n---\n\nA new prompt.\n',
    )
    put(src / "ordinary/SKILL.md", "---\nname: ordinary\n---\n# New\n")
    change(bundle, "2020/01/01/0000_OldAndUnrelated", "agents/Gone", timezone="MST", bundle=True)
    with pytest.raises(AgentDeployError):
        run()
    assert snapshot(ws) == before


def test_change_file_added_during_the_deploy_is_not_the_version(lab, monkeypatch):
    ws, _, bundle, _, run, _ = lab
    change(bundle, "2026/11/30/1550_Before", "agents/Role", bundle=True)

    def read_then_add(*args):
        versions = read_bundle_versions(*args)
        change(bundle, "2026/11/30/1738_During", "agents/Role", bundle=True)
        return versions

    monkeypatch.setattr(deploy_module, "read_bundle_versions", read_then_add)
    run()
    assert banner(ws / PROMPTS[0]).endswith("changeset: 2026/11/30/1550_Before -->")


def test_versioned_agent_is_still_recognized_as_generated(lab):
    ws, _, bundle, state, run, _ = lab
    change(bundle, "2026/11/30/1550_Prompt", "agents/Role", bundle=True)
    run()
    put(
        bundle / "agents/NewRole.md",
        '---\nname: NewRole\nicon: 🤖\ndescription: NewRole\nmodules:\n  - "@Src/instructions/core/modules/module"\n---\n\nThe prompt.\n',
    )
    state["agent"] = "NewRole"
    run()
    retired = (ws / PROMPTS[0]).read_text(encoding="utf-8")
    assert "duet-retired:" in retired
    assert banner(ws / PROMPTS[0]).endswith("changeset: 2026/11/30/1550_Prompt -->")
    assert "changeset:" not in banner(ws / ".claude/agents/NewRole.md")
    assert not (ws / PROMPTS[2]).exists()
    assert not list(ws.rglob("*.bak"))
