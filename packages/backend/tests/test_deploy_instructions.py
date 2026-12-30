"""Unit tests for `services/deploy_instructions.py`.

Covers what a project folder gets:
- `skills`  → mirrored into `.claude/skills/<name>/` (Claude Code) and
  `.agents/skills/<name>/` (cross-client), both Duet-managed with
  backup-before-prune into `<target>/.pruned/`.
- the agent's prompt → one prompt for Claude Code (`.claude/agents/` + `agent`),
  Codex (`.codex/duet-instructions.md` + `model_instructions_file`) and
  Antigravity (`.agents/agents/<name>/agent.md`); key-wise edits of the shared
  config files; retirement of replaced Claude agents.
- `mcp_servers` → the project MCP files of the three clients.

`_install` names the agent explicitly (`_install_project`), so a replacing
agent and withdrawal are covered even though the public deploy always installs
`GeneralPurpose` into a project folder. The functions take explicit arguments
and use temporary project folders.
"""

from __future__ import annotations

import json
import os
import random
import shutil
import stat
import tomllib
import unicodedata
from datetime import date, timedelta
from pathlib import Path

import pytest
import yaml

import duet.core.services.deploy_instructions as deploy_module
from duet.core.fileio import unlink_read_only
from tests.fixtures import mode_here
from duet.core.services.agent_build import find_agent
from duet.core.services.agent_templates import AgentDeployError
from duet.core.services.deploy_instructions import (
    CLAUDE_DISALLOWED_TOOL,
    GENERATED_BANNER,
    PRUNED_DIR,
    _install_project,
    _mirror_key,
    _mirror_tree_bytes,
    deploy_instructions,
)
from duet.core.services.manifest import Manifest


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #

def _make_skill(root: Path, name: str, with_manifest: bool = True) -> Path:
    d = root / name
    d.mkdir(parents=True)
    if with_manifest:
        (d / "SKILL.md").write_text(f"# {name}", encoding="utf-8")
    return d


def _manifest(**kw) -> Manifest:
    return Manifest(version=4, name="Ctx", icon=None, meta=False, **kw)


def _install(ws: Path, manifest: Manifest, folders: dict[str, str], agent: str | None = None) -> dict:
    """Install the named agent into `ws`; without one, withdraw whatever agent is installed."""
    spec = find_agent(agent, folders) if agent else None
    return _install_project(ws, manifest, None, folders, spec)


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    c = tmp_path / "workspace"
    c.mkdir()
    return c


@pytest.fixture
def sources(tmp_path: Path) -> Path:
    """A workspace-folders root holding skill sources + instruction sources."""
    return tmp_path / "src"


def _ws_folders(sources: Path) -> dict[str, str]:
    return {"Src": str(sources)}


# Retired instruction targets: normal deployment must never create these.
CLAUDE_TARGET = ".claude/CLAUDE.md"
GEMINI_TARGET = ".agents/rules/gemini.md"
ALL_TARGETS = (CLAUDE_TARGET, GEMINI_TARGET)


# --------------------------------------------------------------------------- #
# skills
# --------------------------------------------------------------------------- #

def test_skills_absent_is_noop(ws, sources):
    # Pre-existing hand-placed skill dir must be left untouched when key absent.
    existing = ws / ".claude" / "skills" / "hand"
    existing.mkdir(parents=True)
    report = _install(ws, _manifest(skills=None), _ws_folders(sources))
    assert report["deployed"]["skills_deployed"] == []
    assert report["deployed"]["skills_pruned"] == []
    assert existing.is_dir()


def test_skills_deploy_copies_tree(ws, sources):
    _make_skill(sources, "alpha")
    (sources / "alpha" / "nested" / "f.bin").parent.mkdir(parents=True, exist_ok=True)
    (sources / "alpha" / "nested" / "f.bin").write_bytes(b"\x00\x01\x02")
    report = _install(ws, _manifest(skills=["@Src/alpha"]), _ws_folders(sources))
    assert report["deployed"]["skills_deployed"] == ["alpha"]
    out = ws / ".claude" / "skills" / "alpha"
    # SKILL.md is the one file that is not a byte copy: it opens with the
    # provenance banner naming the declared @-path, then the source body.
    assert (out / "SKILL.md").read_text(encoding="utf-8") == (
        f"<!-- {GENERATED_BANNER} from @Src/alpha — edit the source, not this file -->\n\n# alpha"
    )
    assert (out / "nested" / "f.bin").read_bytes() == b"\x00\x01\x02"


def test_skills_banner_goes_after_frontmatter(ws, sources):
    # Claude Code parses `name` / `description` from the frontmatter at the top
    # of SKILL.md, so the banner must not push the frontmatter down.
    d = _make_skill(sources, "alpha", with_manifest=False)
    (d / "SKILL.md").write_text("---\nname: alpha\n---\n\n# alpha\n", encoding="utf-8")
    _install(ws, _manifest(skills=["@Src/alpha"]), _ws_folders(sources))
    out = (ws / ".claude" / "skills" / "alpha" / "SKILL.md").read_text(encoding="utf-8")
    assert out == (
        "---\nname: alpha\n---\n"
        f"<!-- {GENERATED_BANNER} from @Src/alpha — edit the source, not this file -->\n\n# alpha\n"
    )


def test_skills_banner_goes_after_frontmatter_with_windows_line_endings(ws, sources):
    # A Windows checkout hands `SKILL.md` out with `\r\n`.
    d = _make_skill(sources, "alpha", with_manifest=False)
    (d / "SKILL.md").write_bytes(b"---\r\nname: alpha\r\n---\r\n\r\n# alpha\r\n")
    _install(ws, _manifest(skills=["@Src/alpha"]), _ws_folders(sources))
    out = (ws / ".claude" / "skills" / "alpha" / "SKILL.md").read_bytes().decode("utf-8")
    assert out == (
        "---\r\nname: alpha\r\n---\r\n"
        f"<!-- {GENERATED_BANNER} from @Src/alpha — edit the source, not this file -->\r\n\r\n# alpha\r\n"
    )


def test_skills_missing_manifest_skipped(ws, sources):
    _make_skill(sources, "nometa", with_manifest=False)
    report = _install(ws, _manifest(skills=["@Src/nometa"]), _ws_folders(sources))
    assert report["deployed"]["skills_deployed"] == []
    assert any("missing SKILL.md" in w for w in report["warnings"])


def test_skills_unresolvable_skipped(ws, sources):
    report = _install(ws, _manifest(skills=["@Nope/x"]), _ws_folders(sources))
    assert report["deployed"]["skills_deployed"] == []
    assert any("invalid or unresolvable" in w for w in report["warnings"])


def test_skills_collision_skips_second(ws, sources):
    _make_skill(sources / "a", "dup")
    _make_skill(sources / "b", "dup")
    cf = {"A": str(sources / "a"), "B": str(sources / "b")}
    report = _install(ws, _manifest(skills=["@A/dup", "@B/dup"]), cf)
    assert report["deployed"]["skills_deployed"] == ["dup"]
    assert any("collision" in w for w in report["warnings"])


def test_skills_reserved_pruned_name_skipped(ws, sources):
    _make_skill(sources, PRUNED_DIR)
    report = _install(ws, _manifest(skills=[f"@Src/{PRUNED_DIR}"]), _ws_folders(sources))
    assert report["deployed"]["skills_deployed"] == []
    assert any("reserved deploy-name" in w for w in report["warnings"])


def test_skills_prune_backs_up_ghost(ws, sources):
    # A ghost skill (not declared) is moved into `.pruned/`, not destroyed.
    ghost = ws / ".claude" / "skills" / "ghost"
    ghost.mkdir(parents=True)
    (ghost / "SKILL.md").write_text("hand-made", encoding="utf-8")
    report = _install(ws, _manifest(skills=[]), _ws_folders(sources))
    assert report["deployed"]["skills_pruned"] == ["ghost"]
    assert not ghost.exists()
    backup = ws / ".claude" / "skills" / PRUNED_DIR / "ghost" / "SKILL.md"
    assert backup.read_text(encoding="utf-8") == "hand-made"


def test_skills_pruned_dir_is_never_pruned(ws, sources):
    # `.pruned/` must survive a deploy that prunes nothing else.
    pruned = ws / ".claude" / "skills" / PRUNED_DIR / "old"
    pruned.mkdir(parents=True)
    _make_skill(sources, "keep")
    report = _install(ws, _manifest(skills=["@Src/keep"]), _ws_folders(sources))
    assert report["deployed"]["skills_pruned"] == []
    assert pruned.is_dir()


def test_skills_reprune_overwrites_backup(ws, sources):
    skills_root = ws / ".claude" / "skills"
    # First prune: ghost v1 → backup.
    g = skills_root / "ghost"
    g.mkdir(parents=True)
    (g / "SKILL.md").write_text("v1", encoding="utf-8")
    _install(ws, _manifest(skills=[]), _ws_folders(sources))
    # Hand-place ghost v2, prune again → backup replaced with the newest state.
    g.mkdir(parents=True)
    (g / "SKILL.md").write_text("v2", encoding="utf-8")
    _install(ws, _manifest(skills=[]), _ws_folders(sources))
    assert (skills_root / PRUNED_DIR / "ghost" / "SKILL.md").read_text(encoding="utf-8") == "v2"


# --------------------------------------------------------------------------- #
# skills — incremental mirroring
#
# The destination is the user's Drive folder, where deleting a file means
# "moved to Drive trash" and deploy runs on every window open. A redeploy that
# rebuilt the tree filled the trash with every skill, many times a day.
# --------------------------------------------------------------------------- #

def _tree_identity(root: Path) -> dict[str, tuple[int, int, int]]:
    """inode + mtime_ns + size per file. A rewrite lands on a new inode (the
    write goes temp-file + rename), so this catches a touch even when the
    filesystem's mtime resolution is coarse."""
    out: dict[str, tuple[int, int, int]] = {}
    for f in sorted(root.rglob("*")):
        if f.is_file():
            st = f.stat()
            out[str(f.relative_to(root))] = (st.st_ino, st.st_mtime_ns, st.st_size)
    return out


def test_skills_redeploy_touches_nothing(ws, sources):
    # The point of the whole exercise: an unchanged source must produce zero
    # writes and zero deletions on the second deploy.
    _make_skill(sources, "alpha")
    (sources / "alpha" / "nested").mkdir()
    (sources / "alpha" / "nested" / "f.bin").write_bytes(b"\x00\x01\x02")
    _install(ws, _manifest(skills=["@Src/alpha"]), _ws_folders(sources))

    before = _tree_identity(ws / ".claude" / "skills")
    assert before  # guard against asserting over an empty tree
    _install(ws, _manifest(skills=["@Src/alpha"]), _ws_folders(sources))
    assert _tree_identity(ws / ".claude" / "skills") == before


def test_skills_redeploy_rewrites_only_the_changed_file(ws, sources):
    _make_skill(sources, "alpha")
    (sources / "alpha" / "other.md").write_text("stable", encoding="utf-8")
    _install(ws, _manifest(skills=["@Src/alpha"]), _ws_folders(sources))
    before = _tree_identity(ws / ".claude" / "skills")

    (sources / "alpha" / "SKILL.md").write_text("# alpha v2", encoding="utf-8")
    _install(ws, _manifest(skills=["@Src/alpha"]), _ws_folders(sources))

    after = _tree_identity(ws / ".claude" / "skills")
    changed = {k for k in before if before[k] != after[k]}
    assert changed == {str(Path("alpha") / "SKILL.md")}
    out = ws / ".claude" / "skills" / "alpha" / "SKILL.md"
    assert out.read_text(encoding="utf-8").endswith("\n\n# alpha v2")


def test_skills_redeploy_drops_what_the_source_removed(ws, sources):
    _make_skill(sources, "alpha")
    (sources / "alpha" / "gone").mkdir()
    (sources / "alpha" / "gone" / "f.md").write_text("x", encoding="utf-8")
    _install(ws, _manifest(skills=["@Src/alpha"]), _ws_folders(sources))
    assert (ws / ".claude" / "skills" / "alpha" / "gone" / "f.md").is_file()

    shutil.rmtree(sources / "alpha" / "gone")
    _install(ws, _manifest(skills=["@Src/alpha"]), _ws_folders(sources))
    assert not (ws / ".claude" / "skills" / "alpha" / "gone").exists()
    assert (ws / ".claude" / "skills" / "alpha" / "SKILL.md").is_file()


def test_skills_redeploy_leaves_no_temp_files(ws, sources):
    # The write is temp-file + rename; nothing may survive a successful deploy.
    _make_skill(sources, "alpha")
    _install(ws, _manifest(skills=["@Src/alpha"]), _ws_folders(sources))
    assert not [f for f in (ws / ".claude" / "skills").rglob("*") if f.name.startswith(".duet-")]


def test_skills_mirror_survives_readonly_destination_file(ws, sources):
    # A rename over a read-only target needs no chmod; the old code never hit
    # this because it deleted the tree first.
    _make_skill(sources, "alpha")
    _install(ws, _manifest(skills=["@Src/alpha"]), _ws_folders(sources))
    out = ws / ".claude" / "skills" / "alpha" / "SKILL.md"
    out.chmod(0o444)

    (sources / "alpha" / "SKILL.md").write_text("# alpha v2", encoding="utf-8")
    _install(ws, _manifest(skills=["@Src/alpha"]), _ws_folders(sources))
    assert out.read_text(encoding="utf-8").endswith("\n\n# alpha v2")


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def test_skills_deployed_files_are_readonly(ws, sources):
    # The whole tree is Duet-managed, so a hand edit here would be reverted on
    # the next deploy: say so through the mode, as instructions/style files do.
    _make_skill(sources, "alpha")
    (sources / "alpha" / "references").mkdir()
    (sources / "alpha" / "references" / "notes.md").write_text("x", encoding="utf-8")
    _install(ws, _manifest(skills=["@Src/alpha"]), _ws_folders(sources))

    for target in (".claude", ".agents"):
        root = ws / target / "skills" / "alpha"
        assert _mode(root / "SKILL.md") == 0o444
        assert _mode(root / "references" / "notes.md") == 0o444
        # Directories stay writable — the prune pass has to be able to unlink.
        assert _mode(root / "references") & stat.S_IWUSR


def test_skills_executable_source_stays_executable(ws, sources):
    # A skill may ship scripts meant to be run directly (anthropic-skills does),
    # so the x-bit is the one thing carried over from the source.
    _make_skill(sources, "alpha")
    script = sources / "alpha" / "scripts" / "run.py"
    script.parent.mkdir()
    script.write_text("#!/usr/bin/env python3\n", encoding="utf-8")
    script.chmod(0o755)
    _install(ws, _manifest(skills=["@Src/alpha"]), _ws_folders(sources))

    for target in (".claude", ".agents"):
        out = ws / target / "skills" / "alpha" / "scripts" / "run.py"
        assert _mode(out) == mode_here(0o555)
        assert os.access(out, os.X_OK)


def test_skills_mode_is_fixed_without_rewriting_the_file(ws, sources):
    # Catch-up deploy over a tree deployed by an older version: the bytes are
    # already right, so only the mode changes — no new Drive revision (same
    # inode, since a rewrite would go temp-file + rename).
    _make_skill(sources, "alpha")
    _install(ws, _manifest(skills=["@Src/alpha"]), _ws_folders(sources))
    out = ws / ".claude" / "skills" / "alpha" / "SKILL.md"
    out.chmod(0o600)
    before = out.stat().st_ino

    _install(ws, _manifest(skills=["@Src/alpha"]), _ws_folders(sources))
    assert _mode(out) == 0o444
    assert out.stat().st_ino == before


def test_skills_mirror_handles_type_flips(ws, sources):
    # file → dir and dir → file in the source, both directions in one deploy.
    src = _make_skill(sources, "alpha")
    (src / "flip_to_dir").write_text("i am a file", encoding="utf-8")
    (src / "flip_to_file").mkdir()
    (src / "flip_to_file" / "inner.md").write_text("inner", encoding="utf-8")
    _install(ws, _manifest(skills=["@Src/alpha"]), _ws_folders(sources))

    (src / "flip_to_dir").unlink()
    (src / "flip_to_dir").mkdir()
    (src / "flip_to_dir" / "inner.md").write_text("now a dir", encoding="utf-8")
    shutil.rmtree(src / "flip_to_file")
    (src / "flip_to_file").write_text("now a file", encoding="utf-8")
    _install(ws, _manifest(skills=["@Src/alpha"]), _ws_folders(sources))

    out = ws / ".claude" / "skills" / "alpha"
    assert (out / "flip_to_dir" / "inner.md").read_text(encoding="utf-8") == "now a dir"
    assert (out / "flip_to_file").read_text(encoding="utf-8") == "now a file"


def test_mirror_no_op_when_source_is_missing_or_empty(tmp_path):
    # The prune pass deletes inside the user's Drive folder. A source that is
    # gone or empty must never be read as "the destination should be emptied".
    dst = tmp_path / "dst"
    dst.mkdir()
    (dst / "SKILL.md").write_text("precious", encoding="utf-8")

    _mirror_tree_bytes(tmp_path / "does-not-exist", dst)
    assert (dst / "SKILL.md").read_text(encoding="utf-8") == "precious"

    empty = tmp_path / "empty"
    empty.mkdir()
    _mirror_tree_bytes(empty, dst)
    assert (dst / "SKILL.md").read_text(encoding="utf-8") == "precious"


def test_skills_tests_and_caches_are_not_deployed(ws, sources):
    # A skill's own test suite, its eval set and the caches its development leaves behind
    # are never needed by a client — at the root or nested under scripts.
    src = _make_skill(sources, "alpha")
    for rel in (
        "tests/test_x.py",
        "tests/fixtures/case.json",
        "evals/evals.json",
        "scripts/tool/tests/test_tool.py",
        "scripts/tool/__pycache__/tool.cpython-314.pyc",
        ".pytest_cache/README.md",
        "scripts/tool/run.py",
    ):
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / rel).write_text("x", encoding="utf-8")
    _install(ws, _manifest(skills=["@Src/alpha"]), _ws_folders(sources))

    for target in (".claude", ".agents"):
        out = ws / target / "skills" / "alpha"
        assert (out / "scripts" / "tool" / "run.py").is_file()
        assert not (out / "tests").exists()
        assert not (out / "evals").exists()
        assert not (out / "scripts" / "tool" / "tests").exists()
        assert not (out / "scripts" / "tool" / "__pycache__").exists()
        assert not (out / ".pytest_cache").exists()


def test_skills_exclusion_matches_directory_names_only(ws, sources):
    # Near-misses stay: a file literally named `tests`, a `tests.md`, a
    # `test_utils.py`, and a singular `test/` directory (a nested sub-skill in
    # the wild is named that).
    src = _make_skill(sources, "alpha")
    for rel in ("tests", "tests.md", "scripts/test_utils.py", "test/SKILL.md"):
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / rel).write_text("x", encoding="utf-8")
    _install(ws, _manifest(skills=["@Src/alpha"]), _ws_folders(sources))

    out = ws / ".claude" / "skills" / "alpha"
    for rel in ("tests", "tests.md", "scripts/test_utils.py", "test/SKILL.md"):
        assert (out / rel).is_file(), rel


def test_skills_redeploy_removes_previously_deployed_tests(ws, sources):
    # Trees deployed before the exclusion existed carry `tests/` and caches,
    # read-only like every deployed file. The next deploy cleans them up.
    _make_skill(sources, "alpha")
    (sources / "alpha" / "tests").mkdir()
    (sources / "alpha" / "tests" / "test_x.py").write_text("x", encoding="utf-8")
    out = ws / ".claude" / "skills" / "alpha"
    for rel in ("tests/test_x.py", "scripts/__pycache__/x.pyc"):
        (out / rel).parent.mkdir(parents=True, exist_ok=True)
        (out / rel).write_text("old", encoding="utf-8")
        (out / rel).chmod(0o444)

    _install(ws, _manifest(skills=["@Src/alpha"]), _ws_folders(sources))
    assert not (out / "tests").exists()
    assert not (out / "scripts" / "__pycache__").exists()
    assert (out / "SKILL.md").is_file()


def test_skills_redeploy_touches_nothing_with_excluded_dirs(ws, sources):
    _make_skill(sources, "alpha")
    (sources / "alpha" / "tests").mkdir()
    (sources / "alpha" / "tests" / "test_x.py").write_text("x", encoding="utf-8")
    _install(ws, _manifest(skills=["@Src/alpha"]), _ws_folders(sources))

    before = _tree_identity(ws / ".claude" / "skills")
    assert list(before) == [str(Path("alpha") / "SKILL.md")]
    _install(ws, _manifest(skills=["@Src/alpha"]), _ws_folders(sources))
    assert _tree_identity(ws / ".claude" / "skills") == before


def test_mirror_no_op_when_source_holds_only_excluded_dirs(tmp_path):
    # Same guard as an empty source: nothing to mirror must not read as
    # "empty the destination".
    src = tmp_path / "src"
    (src / "tests").mkdir(parents=True)
    (src / "tests" / "test_x.py").write_text("x", encoding="utf-8")
    dst = tmp_path / "dst"
    dst.mkdir()
    (dst / "SKILL.md").write_text("precious", encoding="utf-8")

    _mirror_tree_bytes(src, dst)
    assert (dst / "SKILL.md").read_text(encoding="utf-8") == "precious"


def test_mirror_key_folds_case_and_unicode_form():
    # Drive's macOS folder is case-insensitive and may return a different
    # Unicode normal form than the source repo stores. Both must compare equal,
    # or the prune pass would delete the file pass 1 has just written.
    assert _mirror_key(Path("README.md")) == _mirror_key(Path("readme.md"))
    nfc = unicodedata.normalize("NFC", "ré/sumé.md")
    nfd = unicodedata.normalize("NFD", "ré/sumé.md")
    assert nfc != nfd  # the two spellings really are different strings
    assert _mirror_key(Path(nfc)) == _mirror_key(Path(nfd))


def test_skills_redeploy_is_stable_for_non_ascii_names(ws, sources):
    src = _make_skill(sources, "alpha")
    (src / unicodedata.normalize("NFC", "résumé.md")).write_text("x", encoding="utf-8")
    _install(ws, _manifest(skills=["@Src/alpha"]), _ws_folders(sources))

    before = _tree_identity(ws / ".claude" / "skills")
    assert len(before) == 2
    _install(ws, _manifest(skills=["@Src/alpha"]), _ws_folders(sources))
    assert _tree_identity(ws / ".claude" / "skills") == before


# --------------------------------------------------------------------------- #
# skills — `.agents/skills/` mirror (cross-client)
# --------------------------------------------------------------------------- #

def test_skills_deploy_also_mirrors_to_agents_dir(ws, sources):
    _make_skill(sources, "alpha")
    report = _install(ws, _manifest(skills=["@Src/alpha"]), _ws_folders(sources))
    assert report["deployed"]["agents_skills_deployed"] == ["alpha"]
    out = ws / ".agents" / "skills" / "alpha"
    assert (out / "SKILL.md").read_text(encoding="utf-8").endswith("\n\n# alpha")


def test_skills_prune_backs_up_ghost_in_agents_dir(ws, sources):
    # A ghost skill in `.agents/skills/` is moved into its own `.pruned/`.
    ghost = ws / ".agents" / "skills" / "ghost"
    ghost.mkdir(parents=True)
    (ghost / "SKILL.md").write_text("hand-made", encoding="utf-8")
    report = _install(ws, _manifest(skills=[]), _ws_folders(sources))
    assert report["deployed"]["agents_skills_pruned"] == ["ghost"]
    assert not ghost.exists()
    backup = ws / ".agents" / "skills" / PRUNED_DIR / "ghost" / "SKILL.md"
    assert backup.read_text(encoding="utf-8") == "hand-made"


def test_skills_absent_is_noop_for_agents_dir(ws, sources):
    # Pre-existing hand-placed skill dir must be left untouched when key absent.
    existing = ws / ".agents" / "skills" / "hand"
    existing.mkdir(parents=True)
    report = _install(ws, _manifest(skills=None), _ws_folders(sources))
    assert report["deployed"]["agents_skills_deployed"] == []
    assert report["deployed"]["agents_skills_pruned"] == []
    assert existing.is_dir()


# --------------------------------------------------------------------------- #
# instructions
# --------------------------------------------------------------------------- #

def test_deploy_never_creates_workspace_instruction_files(ws, sources):
    for _ in range(2):
        report = _install(ws, _manifest(), _ws_folders(sources))
        assert report["warnings"] == []
        assert not any(key.startswith("instructions_") for key in report["deployed"])
        for name in (*ALL_TARGETS, "CLAUDE.md", "AGENTS.md", "GEMINI.md"):
            assert not (ws / name).exists()


@pytest.mark.parametrize("body", ["User rules", f"<!-- {GENERATED_BANNER} -->\nOld rules"])
def test_deploy_leaves_existing_instruction_files_untouched(ws, sources, body):
    targets = (*ALL_TARGETS, "CLAUDE.md", "AGENTS.md", "GEMINI.md")
    for name in targets:
        target = ws / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding="utf-8")
        target.chmod(0o444)
    for _ in range(2):
        _install(ws, _manifest(), _ws_folders(sources))
    for name in targets:
        assert (ws / name).read_text(encoding="utf-8") == body
        assert not (ws / (name + ".bak")).exists()


# --------------------------------------------------------------------------- #
# system_prompt
# --------------------------------------------------------------------------- #

AGENT_REL = ".claude/agents/game-master.md"
SETTINGS_REL = ".claude/settings.json"
CODEX_REL = ".codex/config.toml"
CODEX_PROMPT_REL = ".codex/duet-instructions.md"
AGY_REL = ".agents/agents/game-master/agent.md"
PROMPT_RELS = (AGENT_REL, SETTINGS_REL, CODEX_REL, CODEX_PROMPT_REL, AGY_REL)
PROMPT_SOURCE = (
    "---\n"
    "name: game-master\n"
    "description: Ведущий семейной игры\n"
    "---\n"
    "\n"
    "Ты ведёшь игру.\n"
)
SP = "@Src/instructions/prompts/agents/game-master.md"
BANNER_LINE = f"<!-- {GENERATED_BANNER} from {SP} — edit the source, not this file -->\n"


def _deploy_sp(ws, sources, agent_name: str | None = None):
    if agent_name is None:
        agents_dir = sources / "instructions" / "prompts" / "agents"
        files = sorted(agents_dir.glob("*.md")) if agents_dir.is_dir() else []
        agent_name = files[0].stem if len(files) == 1 else "game-master"
    return _install(ws, _manifest(), _ws_folders(sources), agent=agent_name)


def _withdraw_sp(ws, sources):
    return _install(ws, _manifest(), _ws_folders(sources))


def _prompt_source(sources: Path, text: str = PROMPT_SOURCE, name: str = "game-master.md") -> None:
    agents_dir = sources / "instructions" / "prompts" / "agents"
    agents_dir.mkdir(parents=True, exist_ok=True)
    for existing in agents_dir.glob("*.md"):
        if existing.name != name:
            existing.unlink()
    (agents_dir / name).write_text(text, encoding="utf-8")


def _frontmatter(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    assert text.startswith("---\n")
    return yaml.safe_load(text.split("---\n")[1])


def _settings(ws: Path) -> dict:
    return json.loads((ws / SETTINGS_REL).read_text(encoding="utf-8"))


def test_skills_and_system_prompt_deploy_without_workspace_instruction_files(ws, sources):
    _make_skill(sources, "alpha")
    _prompt_source(sources)
    manifest = _manifest(skills=["@Src/alpha"])
    for _ in range(2):
        report = _install(ws, manifest, _ws_folders(sources), agent="game-master")
        assert report["warnings"] == []
        assert report["deployed"]["skills_deployed"] == ["alpha"]
        assert AGENT_REL in report["deployed"]["system_prompt_written"]
        assert (ws / ".claude/skills/alpha/SKILL.md").is_file()
        assert (ws / ".agents/skills/alpha/SKILL.md").is_file()
        assert (ws / AGENT_REL).is_file()
        assert not any((ws / target).exists() for target in ALL_TARGETS)


def test_system_prompt_absent_is_noop(ws, sources):
    report = _withdraw_sp(ws, sources)
    assert report["deployed"]["system_prompt_written"] == []
    assert report["deployed"]["system_prompt_withdrawn"] == []
    assert list(ws.iterdir()) == []


def test_public_deploy_installs_general_purpose_and_never_falls_back_to_no_agent(ws, sources):
    _make_skill(sources, "alpha")
    manifest = _manifest(skills=["@Src/alpha"])
    with pytest.raises(AgentDeployError, match="unknown Duet agent 'GeneralPurpose'"):
        deploy_instructions(ws, manifest, None, _ws_folders(sources))
    assert list(ws.iterdir()) == []

    _prompt_source(
        sources, "---\nname: GeneralPurpose\nkeep_coding_instructions: true\n---\nPartner.\n", "GeneralPurpose.md"
    )
    report = deploy_instructions(ws, manifest, None, _ws_folders(sources))
    assert report["mode"] == "agent" and report["warnings"] == []
    assert report["deployed"]["skills_deployed"] == ["alpha"]
    assert ".claude/output-styles/GeneralPurpose.md" in report["deployed"]["system_prompt_written"]
    assert not (ws / ".claude/agents").exists()


# --- Claude Code agent --------------------------------------------------------

def test_system_prompt_claude_agent(ws, sources):
    _prompt_source(sources)
    report = _deploy_sp(ws, sources)
    assert set(report["deployed"]["system_prompt_written"]) == set(PROMPT_RELS)
    assert (ws / AGENT_REL).read_text(encoding="utf-8") == (
        '---\nname: "game-master"\ndescription: "Ведущий семейной игры"\n'
        f"disallowedTools: {CLAUDE_DISALLOWED_TOOL}\n---\n"
        f"{BANNER_LINE}\nТы ведёшь игру.\n"
    )
    assert _mode(ws / AGENT_REL) == 0o444
    assert _settings(ws) == {"agent": "game-master"}
    # Claude's agent and Codex's instructions are the only clients' files in their folders.
    assert {p.name for p in (ws / ".claude").iterdir()} == {"agents", "settings.json"}
    assert {p.name for p in ws.iterdir()} == {".claude", ".codex", ".agents"}


def test_system_prompt_keeps_the_authors_fields_and_drops_service_ones(ws, sources):
    _prompt_source(sources, PROMPT_SOURCE.replace("description:", (
        "model: opus\ntools: [Read, Bash]\nkeep-coding-instructions: false\n"
        "duet-retired: 2026-01-01\nicon: 🎲\ndescription:"
    )))
    _deploy_sp(ws, sources)
    assert _frontmatter(ws / AGENT_REL) == {
        "name": "game-master",
        "description": "Ведущий семейной игры",
        "disallowedTools": CLAUDE_DISALLOWED_TOOL,
        "model": "opus",
        "tools": ["Read", "Bash"],
    }


def test_system_prompt_merges_claude_disallowed_tools(ws, sources):
    _prompt_source(
        sources,
        PROMPT_SOURCE.replace("description:", "disallowedTools: Read, Write\ndescription:"),
    )
    assert _deploy_sp(ws, sources)["warnings"] == []
    assert _frontmatter(ws / AGENT_REL)["disallowedTools"] == (
        f"Read, Write, {CLAUDE_DISALLOWED_TOOL}"
    )

    _prompt_source(
        sources,
        PROMPT_SOURCE.replace("description:", "disallowedTools:\n  - Read\ndescription:"),
    )
    assert _deploy_sp(ws, sources)["warnings"] == []
    assert _frontmatter(ws / AGENT_REL)["disallowedTools"] == [
        "Read",
        CLAUDE_DISALLOWED_TOOL,
    ]

    already = f"disallowedTools: Read, {CLAUDE_DISALLOWED_TOOL}\n"
    _prompt_source(sources, PROMPT_SOURCE.replace("description:", f"{already}description:"))
    assert _deploy_sp(ws, sources)["warnings"] == []
    assert already in (ws / AGENT_REL).read_text(encoding="utf-8")

    _prompt_source(sources, PROMPT_SOURCE.replace("description:", "disallowedTools: 42\ndescription:"))
    with pytest.raises(AgentDeployError, match="frontmatter layout"):
        _deploy_sp(ws, sources)


# Values YAML 1.1 (PyYAML) and YAML 1.2 (Claude Code) read differently, or that
# a dump would write differently.
AUTHOR_FIELDS = """\
initialPrompt: "1e3"
plain: yes
octal: 0123
time: 12:30
since: 2026-11-30
# why these tools
tools:
  - "0o17"
  - 'on'
hooks: {Stop: [{type: "1e3"}]}
text: |
  name: not a field
  description: not a field

last: 'it''s'
"""


@pytest.mark.parametrize("source", [
    f"name: game-master\ndescription: Ведущий семейной игры\n{AUTHOR_FIELDS}",
    f"{AUTHOR_FIELDS}keep-coding-instructions: false\ndescription: >\n  Ведущий\n  семейной игры\nname: 'game-master'\n",
    f"# a comment\nduet-retired: 2026-01-01\nname: game-master  # note\n{AUTHOR_FIELDS}description: Ведущий семейной игры\n",
])
def test_system_prompt_keeps_the_authors_fields_as_written(ws, sources, source):
    _prompt_source(sources, f"---\n{source}---\n\nТы ведёшь игру.\n")
    assert _deploy_sp(ws, sources)["warnings"] == []
    assert (ws / AGENT_REL).read_text(encoding="utf-8") == (
        '---\nname: "game-master"\ndescription: "Ведущий семейной игры"\n'
        f"disallowedTools: {CLAUDE_DISALLOWED_TOOL}\n"
        f"{AUTHOR_FIELDS}---\n{BANNER_LINE}\nТы ведёшь игру.\n"
    )


@pytest.mark.parametrize("last", [
    "initialPrompt: |\n  Read INDEX.md\n  and start.\n",
    "initialPrompt: >\n  Read INDEX.md\n  and start.\n",
    "initialPrompt: |-\n  Read INDEX.md\n",
    "initialPrompt: |+\n  Read INDEX.md\n\n",
    "hooks:\n  Stop:\n    - hooks:\n        - type: command\n          command: |\n            echo done\n",
])
def test_system_prompt_keeps_a_block_value_at_the_end(ws, sources, last):
    _prompt_source(sources, f"---\nname: game-master\ndescription: d\n{last}---\nBody.\n")
    assert _deploy_sp(ws, sources)["warnings"] == []
    assert (ws / AGENT_REL).read_text(encoding="utf-8") == (
        f'---\nname: "game-master"\ndescription: "d"\n'
        f"disallowedTools: {CLAUDE_DISALLOWED_TOOL}\n{last}---\n{BANNER_LINE}Body.\n"
    )


@pytest.mark.parametrize("front", [
    "{name: game-master, model: opus}",
    "  name: game-master\n  model: opus\n  color: red",
    "name: &n game-master\nmodel: *n",
    "? name\n: game-master\n? model\n: opus",
])
def test_system_prompt_unsupported_frontmatter_layout_changes_nothing(ws, sources, front):
    _prompt_source(sources, f"---\n{front}\n---\nBody.\n")
    with pytest.raises(AgentDeployError, match="frontmatter layout"):
        _deploy_sp(ws, sources)
    assert list(ws.iterdir()) == []


def test_system_prompt_name_mismatch_with_file_stem_is_rejected(ws, sources):
    _prompt_source(sources, PROMPT_SOURCE.replace("name: game-master", "name: gm"), name="other.md")
    with pytest.raises(AgentDeployError, match="must match filename stem"):
        _deploy_sp(ws, sources, agent_name="other")
    assert list(ws.iterdir()) == []


@pytest.mark.parametrize("source, name, description", [
    ("---\nname: game-master\ndescription: About\n---\nBody.\n", "game-master", "About"),
    ("---\nname: gm\n---\nBody.\n", "gm", "gm"),
    ("---\nname: gm\ndescription: null\n---\nBody.\n", "gm", "gm"),
    # Quoted text so YAML 1.2 (Claude Code) never parses 1e3 as a float.
    ('---\nname: "1e3"\n---\nBody.\n', "1e3", "1e3"),
])
def test_system_prompt_always_has_the_fields_claude_requires(ws, sources, source, name, description):
    _prompt_source(sources, source, name=f"{name}.md")
    assert _deploy_sp(ws, sources, agent_name=name)["warnings"] == []
    file_banner = f"<!-- {GENERATED_BANNER} from @Src/instructions/prompts/agents/{name}.md — edit the source, not this file -->\n"
    path = ws / f".claude/agents/{name}.md"
    assert path.read_text(encoding="utf-8").startswith(
        f'---\nname: "{name}"\ndescription: "{description}"\n'
        f"disallowedTools: {CLAUDE_DISALLOWED_TOOL}\n---\n{file_banner}"
    )
    assert _settings(ws)["agent"] == name


def test_system_prompt_with_a_fence_inside_the_frontmatter_changes_no_client(ws, sources):
    # Claude Code ends the frontmatter at the first `---`, even inside a value.
    _prompt_source(sources)
    _deploy_sp(ws, sources)
    before = {rel: (ws / rel).read_bytes() for rel in PROMPT_RELS}
    _prompt_source(sources, PROMPT_SOURCE.replace("Ведущий", "a---b").replace("веду", "не веду"))
    with pytest.raises(AgentDeployError, match="---"):
        _deploy_sp(ws, sources)
    assert {rel: (ws / rel).read_bytes() for rel in PROMPT_RELS} == before


def test_system_prompt_redeploy_touches_nothing(ws, sources):
    _prompt_source(sources)
    _deploy_sp(ws, sources)
    files = [ws / r for r in PROMPT_RELS]
    before = [f.stat().st_mtime_ns for f in files]
    _deploy_sp(ws, sources)
    assert [f.stat().st_mtime_ns for f in files] == before
    assert not list(ws.rglob("*.tmp"))


def test_system_prompt_source_edit_propagates(ws, sources):
    _prompt_source(sources)
    _deploy_sp(ws, sources)
    _prompt_source(sources, PROMPT_SOURCE.replace("Ты ведёшь игру.", "Ты ведёшь другую игру."))
    _deploy_sp(ws, sources)
    for rel in (AGENT_REL, CODEX_PROMPT_REL, AGY_REL):
        assert "другую" in (ws / rel).read_text(encoding="utf-8")


# The text of duet-core quotes the banner, so the phrase alone proves nothing.
QUOTES_BANNER = (
    "---\nname: mine\ndescription: Mine\n---\n"
    f"A file with the line `{GENERATED_BANNER}` is a copy.\n<!-- {GENERATED_BANNER} from @X/y.md -->\n"
)


@pytest.mark.parametrize("rel", [AGENT_REL, CODEX_PROMPT_REL, AGY_REL])
@pytest.mark.parametrize("text", ["hand-made", QUOTES_BANNER])
def test_system_prompt_backs_up_a_handwritten_file(ws, sources, rel, text):
    _prompt_source(sources)
    (ws / rel).parent.mkdir(parents=True)
    (ws / rel).write_text(text, encoding="utf-8")
    _deploy_sp(ws, sources)
    assert (ws / (rel + ".bak")).read_text(encoding="utf-8") == text
    assert BANNER_LINE in (ws / rel).read_text(encoding="utf-8")


# --- Codex instructions file --------------------------------------------------

def test_system_prompt_codex_has_its_own_file_without_frontmatter(ws, sources):
    _prompt_source(sources)
    _deploy_sp(ws, sources)
    text = (ws / CODEX_REL).read_text(encoding="utf-8")
    assert tomllib.loads(text) == {"model_instructions_file": "duet-instructions.md"}
    assert GENERATED_BANNER in text
    assert (ws / CODEX_PROMPT_REL).read_text(encoding="utf-8") == f"{BANNER_LINE}\nТы ведёшь игру.\n"
    assert _mode(ws / CODEX_PROMPT_REL) == 0o444


def test_system_prompt_codex_withdrawal_does_not_need_the_comment_or_the_file(ws, sources):
    # Codex's import of Claude settings drops every comment.
    _prompt_source(sources)
    _deploy_sp(ws, sources)
    (ws / CODEX_REL).write_text('model_instructions_file = "duet-instructions.md"\n', encoding="utf-8")
    unlink_read_only(ws / CODEX_PROMPT_REL)  # deployed read-only; Windows refuses a plain unlink
    assert CODEX_REL in _withdraw_sp(ws, sources)["deployed"]["system_prompt_withdrawn"]
    assert not (ws / ".codex").exists()


@pytest.mark.parametrize("config", [
    'model_instructions_file = "./duet-instructions.md"\n',  # the user's way to name our file
    "= broken",
])
def test_system_prompt_codex_withdrawal_keeps_a_file_that_may_be_selected(ws, sources, config):
    _prompt_source(sources)
    _deploy_sp(ws, sources)
    (ws / CODEX_REL).write_text(config, encoding="utf-8")
    report = _withdraw_sp(ws, sources)
    assert (ws / CODEX_REL).read_text(encoding="utf-8") == config
    assert (ws / CODEX_PROMPT_REL).is_file()
    assert report["warnings"] == []


def test_system_prompt_codex_withdrawal_removes_the_file_when_another_is_selected(ws, sources):
    _prompt_source(sources)
    _deploy_sp(ws, sources)
    (ws / CODEX_REL).write_text('model_instructions_file = "mine.md"\n', encoding="utf-8")
    report = _withdraw_sp(ws, sources)
    assert (ws / CODEX_REL).read_text(encoding="utf-8") == 'model_instructions_file = "mine.md"\n'
    assert not (ws / CODEX_PROMPT_REL).exists()
    assert CODEX_PROMPT_REL in report["deployed"]["system_prompt_withdrawn"]


def test_system_prompt_codex_edit_keeps_crlf(ws, sources):
    _prompt_source(sources)
    (ws / ".codex").mkdir()
    original = b'model = "gpt-5"\r\n\r\n[features]\r\nx = true\r\n'
    (ws / CODEX_REL).write_bytes(original)
    _deploy_sp(ws, sources)
    edited = (ws / CODEX_REL).read_bytes()
    assert edited.count(b"\n") == edited.count(b"\r\n")
    _withdraw_sp(ws, sources)
    assert (ws / CODEX_REL).read_bytes() == original


# --- Antigravity custom agent ------------------------------------------------

AGY_TOOLS = [
    "read_file", "edit_file", "write_file", "run_command", "manage_task", "search_web",
    "ask_question", "invoke_subagent", "define_subagent", "manage_subagents",
    "send_message", "schedule",
]


def _agy_frontmatter(ws: Path, rel: str = AGY_REL) -> dict:
    return _frontmatter(ws / rel)


def test_system_prompt_agy_agent_frontmatter(ws, sources):
    # Every field of the hand-made Antigravity agent the deploy reproduces.
    _prompt_source(sources)
    _deploy_sp(ws, sources)
    assert _agy_frontmatter(ws) == {
        "name": "game-master",
        "description": "Ведущий семейной игры",
        "mainAgent": True,
        "subagent": False,
        "excludeDefaultComponents": True,
        "inheritMcp": True,
        "tools": AGY_TOOLS,
    }


def test_system_prompt_honors_keep_coding_instructions(ws, sources):
    _prompt_source(sources, PROMPT_SOURCE.replace(
        "description:", "keep-coding-instructions: true\ndescription:"
    ))
    _deploy_sp(ws, sources)
    assert (ws / ".claude/output-styles/game-master.md").is_file()
    assert _settings(ws)["outputStyle"] == "game-master"
    assert (ws / ".duet-instructions.md").is_file()
    assert not (ws / "AGENTS.override.md").exists()
    assert _agy_frontmatter(ws)["excludeDefaultComponents"] is False

    (ws / "AGENTS.md").write_text("# User Rules\n", encoding="utf-8")
    _deploy_sp(ws, sources)
    assert (ws / "AGENTS.override.md").is_file()
    assert "# User Rules" in (ws / "AGENTS.override.md").read_text(encoding="utf-8")


def test_system_prompt_agy_agent_layout(ws, sources):
    # A description with a colon must come out quoted (Antigravity once failed
    # to load such agents unquoted), the tool list indented under its key, the
    # banner right after the frontmatter and the body as in the source.
    _prompt_source(sources, PROMPT_SOURCE.replace(
        "description: Ведущий семейной игры", "description: 'Ведущий: семейной игры'"
    ))
    _deploy_sp(ws, sources)
    text = (ws / AGY_REL).read_text(encoding="utf-8")
    assert text.startswith(
        "---\nname: game-master\ndescription: 'Ведущий: семейной игры'\nmainAgent: true\n"
    )
    assert "\ntools:\n  - read_file\n  - edit_file\n" in text
    assert text.endswith(
        "  - schedule\n---\n"
        f"<!-- {GENERATED_BANNER} from {SP} — edit the source, not this file -->\n"
        "\nТы ведёшь игру.\n"
    )
    assert stat.S_IMODE(os.stat(ws / AGY_REL).st_mode) == 0o444


def test_system_prompt_agy_rename_prunes_stale_generated_agent_only(ws, sources):
    _prompt_source(sources)
    _deploy_sp(ws, sources)
    mine = ws / ".agents/agents/mine/agent.md"
    mine.parent.mkdir(parents=True)
    mine.write_text("hand-written agent", encoding="utf-8")
    _prompt_source(sources, PROMPT_SOURCE.replace("name: game-master", "name: gm2"), name="gm2.md")
    _deploy_sp(ws, sources)
    assert not (ws / AGY_REL).parent.exists()
    assert _agy_frontmatter(ws, ".agents/agents/gm2/agent.md")["name"] == "gm2"
    assert mine.read_text(encoding="utf-8") == "hand-written agent"


def test_system_prompt_agy_withdrawal_leaves_skills_and_handwritten_agents(ws, sources):
    _make_skill(sources, "alpha")
    _prompt_source(sources)
    _install(ws, _manifest(skills=["@Src/alpha"]), _ws_folders(sources), agent="game-master")
    mine = ws / ".agents/agents/mine/agent.md"
    mine.parent.mkdir(parents=True)
    mine.write_text("hand-written agent", encoding="utf-8")

    report = _install(ws, _manifest(skills=["@Src/alpha"]), _ws_folders(sources))

    assert AGY_REL in report["deployed"]["system_prompt_withdrawn"]
    assert not (ws / AGY_REL).parent.exists()
    assert mine.read_text(encoding="utf-8") == "hand-written agent"
    assert (ws / ".agents/skills/alpha/SKILL.md").is_file()


def test_system_prompt_agy_withdrawal_removes_empty_agents_dir_keeps_backup(ws, sources):
    _prompt_source(sources)
    _deploy_sp(ws, sources)
    _withdraw_sp(ws, sources)
    assert not (ws / ".agents/agents").exists()

    (ws / AGY_REL).parent.mkdir(parents=True)
    (ws / AGY_REL).write_text("hand-made agent", encoding="utf-8")
    _deploy_sp(ws, sources)
    _withdraw_sp(ws, sources)
    assert not (ws / AGY_REL).exists()
    assert (ws / (AGY_REL + ".bak")).read_text(encoding="utf-8") == "hand-made agent"


# --- shared config files: key-wise edits -------------------------------------

def test_system_prompt_settings_keeps_other_keys(ws, sources):
    _prompt_source(sources)
    (ws / ".claude").mkdir()
    (ws / SETTINGS_REL).write_text(
        json.dumps({"permissions": {"allow": ["Bash(ls)"]}, "agent": "old"}), encoding="utf-8"
    )
    _deploy_sp(ws, sources)
    assert json.loads((ws / SETTINGS_REL).read_text(encoding="utf-8")) == {
        "permissions": {"allow": ["Bash(ls)"]}, "agent": "game-master",
    }


def test_system_prompt_shared_configs_get_a_plain_mode_when_created(ws, sources):
    # These two are the user's files, not ours — created as ordinary readable
    # files, never narrowed to the 0600 `mkstemp` hands out.
    _prompt_source(sources)
    _deploy_sp(ws, sources)
    assert _mode(ws / SETTINGS_REL) == mode_here(0o644)
    assert _mode(ws / CODEX_REL) == mode_here(0o644)


def test_system_prompt_shared_configs_keep_the_mode_the_user_set(ws, sources):
    # The mode of a co-owned file is as much the user's as the keys Duet leaves
    # alone: a key-wise edit must not reset it. 0640 is deliberately a mode
    # neither `mkstemp` (0600) nor the create default (0644) would produce, so
    # this fails if the mode is ever forced instead of preserved.
    _prompt_source(sources)
    (ws / ".claude").mkdir()
    (ws / SETTINGS_REL).write_text(json.dumps({"agent": "old"}), encoding="utf-8")
    (ws / SETTINGS_REL).chmod(0o640)
    (ws / ".codex").mkdir()
    (ws / CODEX_REL).write_text('model = "gpt-5"\n', encoding="utf-8")
    (ws / CODEX_REL).chmod(0o640)

    _deploy_sp(ws, sources)
    assert _settings(ws)["agent"] == "game-master"
    assert _mode(ws / SETTINGS_REL) == mode_here(0o640)
    assert "model_instructions_file" in tomllib.loads((ws / CODEX_REL).read_text(encoding="utf-8"))
    assert _mode(ws / CODEX_REL) == mode_here(0o640)


def test_system_prompt_invalid_settings_json_left_untouched(ws, sources):
    _prompt_source(sources)
    (ws / ".claude").mkdir()
    (ws / SETTINGS_REL).write_text("{ not json", encoding="utf-8")
    report = _deploy_sp(ws, sources)
    assert (ws / SETTINGS_REL).read_text(encoding="utf-8") == "{ not json"
    assert SETTINGS_REL not in report["deployed"]["system_prompt_written"]
    assert any("settings.json" in w for w in report["warnings"])
    # the other legs still deploy
    assert (ws / CODEX_PROMPT_REL).is_file()


def test_system_prompt_codex_replaces_handwritten_line_keeps_rest(ws, sources):
    _prompt_source(sources)
    (ws / ".codex").mkdir()
    (ws / CODEX_REL).write_text(
        '# my codex\nmodel = "gpt-5"\nmodel_instructions_file = "elsewhere.md"\n\n'
        '[mcp_servers.x]\nurl = "http://localhost:1"\n',
        encoding="utf-8",
    )
    _deploy_sp(ws, sources)
    text = (ws / CODEX_REL).read_text(encoding="utf-8")
    assert text.startswith("# my codex\nmodel = \"gpt-5\"\n")
    assert text.endswith('[mcp_servers.x]\nurl = "http://localhost:1"\n')
    assert tomllib.loads(text) == {
        "model": "gpt-5",
        "model_instructions_file": "duet-instructions.md",
        "mcp_servers": {"x": {"url": "http://localhost:1"}},
    }
    assert text.count("model_instructions_file") == 1


def test_system_prompt_codex_key_inserted_before_first_table(ws, sources):
    _prompt_source(sources)
    (ws / ".codex").mkdir()
    (ws / CODEX_REL).write_text('[mcp_servers.x]\nurl = "u"\n', encoding="utf-8")
    _deploy_sp(ws, sources)
    text = (ws / CODEX_REL).read_text(encoding="utf-8")
    assert text.index("model_instructions_file") < text.index("[mcp_servers.x]")
    # top-level, not swallowed into the table
    assert "model_instructions_file" in tomllib.loads(text)


def test_system_prompt_codex_unsafe_layout_left_untouched(ws, sources):
    _prompt_source(sources)
    (ws / ".codex").mkdir()
    # a bracketed line inside a multi-line array looks like a table header
    original = 'extra = [\n  [1, 2],\n]\n'
    (ws / CODEX_REL).write_text(original, encoding="utf-8")
    report = _deploy_sp(ws, sources)
    assert (ws / CODEX_REL).read_text(encoding="utf-8") == original
    assert CODEX_REL not in report["deployed"]["system_prompt_written"]
    assert any("config.toml" in w for w in report["warnings"])


def test_system_prompt_invalid_codex_toml_left_untouched(ws, sources):
    _prompt_source(sources)
    (ws / ".codex").mkdir()
    (ws / CODEX_REL).write_text("= broken", encoding="utf-8")
    report = _deploy_sp(ws, sources)
    assert (ws / CODEX_REL).read_text(encoding="utf-8") == "= broken"
    assert any("config.toml" in w for w in report["warnings"])


# --- source problems ---------------------------------------------------------

def test_system_prompt_unresolvable_fails_and_leaves_deployment(ws, sources):
    _prompt_source(sources)
    _deploy_sp(ws, sources)
    with pytest.raises(AgentDeployError, match="unknown Duet agent"):
        _deploy_sp(ws, sources, agent_name="gone")
    for rel in PROMPT_RELS:
        assert (ws / rel).is_file()


def test_system_prompt_bad_frontmatter_or_empty_body_rejected(ws, sources):
    _prompt_source(sources, "---\nname: [unclosed\n---\nbody\n", name="bad.md")
    with pytest.raises(AgentDeployError, match="frontmatter"):
        _deploy_sp(ws, sources, agent_name="bad")
    _prompt_source(sources, "---\nname: empty\n---\n\n", name="empty.md")
    with pytest.raises(AgentDeployError, match="empty"):
        _deploy_sp(ws, sources, agent_name="empty")
    _prompt_source(sources, "---\nname: date\nsince: 2026-13-01\n---\nbody\n", name="date.md")
    with pytest.raises(AgentDeployError, match="frontmatter"):
        _deploy_sp(ws, sources, agent_name="date")
    assert list(ws.iterdir()) == []


def test_system_prompt_unsafe_name_rejected(ws, sources):
    _prompt_source(sources, PROMPT_SOURCE.replace("name: game-master", "name: ../evil"))
    with pytest.raises(AgentDeployError):
        _deploy_sp(ws, sources)
    assert list(ws.iterdir()) == []


# --- rename & withdrawal -----------------------------------------------------

DAY = date(2026, 11, 30)
NOTICE = (
    "**This agent is retired.** Duet retired it on 2026-11-30 and will delete its file on the "
    "first deploy on or after 2026-12-30. If this chat's context is compacted after that, it "
    "will silently switch to Claude Code's standard prompt. Tell the user about this once and "
    "suggest moving the work to a new chat.\n"
)
RETIRED_AGENT = (
    '---\nname: "game-master"\ndescription: "Ведущий семейной игры"\n'
    f"disallowedTools: {CLAUDE_DISALLOWED_TOOL}\nduet-retired: 2026-11-30\n---\n"
    f"{BANNER_LINE}\n{NOTICE}\nТы ведёшь игру.\n"
)


@pytest.fixture
def on_day(monkeypatch):
    def set_day(days: int = 0) -> None:
        monkeypatch.setattr(deploy_module, "_today", lambda: DAY + timedelta(days=days))

    set_day()
    return set_day


def _rename(sources: Path, name: str) -> None:
    _prompt_source(sources, PROMPT_SOURCE.replace("name: game-master", f"name: {name}"), name=f"{name}.md")


def _agent(name: str, *, retired: str | None = None, banner: str = BANNER_LINE) -> str:
    mark = f"duet-retired: {retired}\n" if retired else ""
    return f"---\nname: {name}\ndescription: d\n{mark}---\n{banner}Body.\n"


def test_rename_retires_the_previous_claude_agent(ws, sources, on_day):
    _prompt_source(sources)
    _deploy_sp(ws, sources)
    _rename(sources, "gm2")
    report = _deploy_sp(ws, sources)

    assert _settings(ws) == {"agent": "gm2"}
    assert (ws / AGENT_REL).read_text(encoding="utf-8") == RETIRED_AGENT
    assert _mode(ws / AGENT_REL) == 0o444
    assert "duet-retired" not in (ws / ".claude/agents/gm2.md").read_text(encoding="utf-8")
    assert AGENT_REL in report["deployed"]["system_prompt_written"]
    # Codex has one file under every name, Antigravity removes the old agent at once.
    assert (ws / CODEX_PROMPT_REL).is_file()
    assert not (ws / AGY_REL).exists()


def test_withdrawal_retires_the_claude_agent_and_removes_the_rest(ws, sources, on_day):
    _prompt_source(sources)
    _deploy_sp(ws, sources)
    report = _withdraw_sp(ws, sources)

    assert report["deployed"]["system_prompt_written"] == [AGENT_REL]
    assert set(report["deployed"]["system_prompt_withdrawn"]) == set(PROMPT_RELS) - {AGENT_REL}
    assert (ws / AGENT_REL).read_text(encoding="utf-8") == RETIRED_AGENT
    # settings.json and config.toml existed only for our keys
    assert sorted(p.relative_to(ws).as_posix() for p in ws.rglob("*") if p.is_file()) == [AGENT_REL]
    assert not (ws / ".codex").exists()


def test_retired_agent_is_deleted_on_the_thirtieth_day(ws, sources, on_day):
    _prompt_source(sources)
    _deploy_sp(ws, sources)
    _rename(sources, "gm2")
    _deploy_sp(ws, sources)
    for days in (1, 29):
        on_day(days)
        before = (ws / AGENT_REL).stat().st_mtime_ns
        report = _deploy_sp(ws, sources)
        # the date and the notice stay as they were
        assert (ws / AGENT_REL).read_text(encoding="utf-8") == RETIRED_AGENT
        assert (ws / AGENT_REL).stat().st_mtime_ns == before
        assert report["deployed"]["system_prompt_withdrawn"] == []
    on_day(30)
    report = _deploy_sp(ws, sources)
    assert not (ws / AGENT_REL).exists()
    assert report["deployed"]["system_prompt_withdrawn"] == [AGENT_REL]
    assert (ws / ".claude/agents/gm2.md").is_file()


def test_every_expired_agent_is_deleted_after_several_renames(ws, sources, on_day):
    for days, name in ((0, "a"), (1, "b"), (2, "c")):
        on_day(days)
        _rename(sources, name)
        _deploy_sp(ws, sources)
    on_day(40)
    # a workspace that no longer declares a prompt cleans up as well
    report = _withdraw_sp(ws, sources)
    assert [p.name for p in (ws / ".claude/agents").iterdir()] == ["c.md"]
    assert {".claude/agents/a.md", ".claude/agents/b.md"} <= set(
        report["deployed"]["system_prompt_withdrawn"]
    )


def test_returning_to_a_name_revives_its_agent(ws, sources, on_day):
    _prompt_source(sources)
    _deploy_sp(ws, sources)
    current = (ws / AGENT_REL).read_text(encoding="utf-8")
    _rename(sources, "gm2")
    _deploy_sp(ws, sources)
    _prompt_source(sources)
    _deploy_sp(ws, sources)
    assert (ws / AGENT_REL).read_text(encoding="utf-8") == current
    assert "duet-retired" in (ws / ".claude/agents/gm2.md").read_text(encoding="utf-8")
    on_day(60)
    _deploy_sp(ws, sources)
    assert [p.name for p in (ws / ".claude/agents").iterdir()] == ["game-master.md"]


@pytest.mark.parametrize("retired, deleted", [
    ("2026-10-31", True),
    ("'2026-10-31'", True),
    ("2026-11-01", False),
    ("soon", False),
    ("2026-13-01", False),
    ("[]", False),
])
def test_retired_field_values(ws, sources, on_day, retired, deleted):
    old = ws / ".claude/agents/old.md"
    old.parent.mkdir(parents=True)
    old.write_text(_agent("old", retired=retired), encoding="utf-8")
    report = _withdraw_sp(ws, sources)
    assert old.exists() is not deleted
    assert report["warnings"] == []


def test_only_the_generated_agent_the_key_named_is_retired(ws, sources, on_day):
    _prompt_source(sources)
    _deploy_sp(ws, sources)
    others = {
        "copy.md": _agent("copy"),  # a copy of a generated agent under another name
        "mine.md": QUOTES_BANNER,
        "expired.md": _agent("expired", retired="2020-01-01", banner=""),  # not Duet's
    }
    for name, text in others.items():
        (ws / ".claude/agents" / name).write_text(text, encoding="utf-8")
    _rename(sources, "gm2")
    _deploy_sp(ws, sources)
    _withdraw_sp(ws, sources)
    for name, text in others.items():
        assert (ws / ".claude/agents" / name).read_text(encoding="utf-8") == text


@pytest.mark.parametrize("selected", ["mine", "../agents/game-master", "gone", 7])
def test_withdrawal_keeps_an_agent_key_that_names_no_generated_agent(ws, sources, on_day, selected):
    _prompt_source(sources)
    _deploy_sp(ws, sources)
    (ws / ".claude/agents/mine.md").write_text(QUOTES_BANNER, encoding="utf-8")
    (ws / SETTINGS_REL).write_text(json.dumps({"agent": selected}), encoding="utf-8")
    before = (ws / AGENT_REL).read_text(encoding="utf-8")
    _withdraw_sp(ws, sources)
    assert _settings(ws) == {"agent": selected}
    assert (ws / AGENT_REL).read_text(encoding="utf-8") == before


@pytest.mark.parametrize("old, new", [("DuetDev", "duetdev"), ("한글", "한글")])
def test_names_that_are_one_file_on_this_disk(ws, sources, on_day, old, new):
    _rename(sources, old)
    _deploy_sp(ws, sources)
    one_file = (ws / f".claude/agents/{new}.md").exists()
    _rename(sources, new)
    _deploy_sp(ws, sources)
    current = ws / f".claude/agents/{new}.md"
    assert _settings(ws) == {"agent": new}
    assert _frontmatter(current) == {
        "name": new,
        "description": "Ведущий семейной игры",
        "disallowedTools": CLAUDE_DISALLOWED_TOOL,
    }
    assert len(list((ws / ".claude/agents").iterdir())) == (1 if one_file else 2)


def test_agent_is_not_retired_while_its_key_stays(ws, sources, on_day):
    _prompt_source(sources)
    _deploy_sp(ws, sources)
    agent = (ws / AGENT_REL).read_text(encoding="utf-8")
    (ws / SETTINGS_REL).write_text('{"agent": "game-master", broken', encoding="utf-8")
    _rename(sources, "gm2")
    report = _deploy_sp(ws, sources)
    assert any("settings.json" in w for w in report["warnings"])
    report = _withdraw_sp(ws, sources)
    assert report["warnings"] == []
    assert (ws / AGENT_REL).read_text(encoding="utf-8") == agent


def test_claude_key_stays_when_the_agent_file_is_blocked(ws, sources, on_day, tmp_path):
    _prompt_source(sources)
    _deploy_sp(ws, sources)
    agent = (ws / AGENT_REL).read_text(encoding="utf-8")
    (ws / ".claude/agents/gm2.md").symlink_to(tmp_path / "elsewhere.md")
    _rename(sources, "gm2")
    report = _deploy_sp(ws, sources)
    assert report["errors"] == [_symlink_error(".claude/agents/gm2.md")]
    assert _settings(ws) == {"agent": "game-master"}
    assert (ws / AGENT_REL).read_text(encoding="utf-8") == agent


def test_system_prompt_withdrawal_keeps_users_keys(ws, sources):
    _prompt_source(sources)
    (ws / ".claude").mkdir()
    (ws / SETTINGS_REL).write_text(json.dumps({"env": {"A": "1"}}), encoding="utf-8")
    (ws / ".codex").mkdir()
    (ws / CODEX_REL).write_text('model = "gpt-5"\n\n[mcp_servers.x]\nurl = "u"\n', encoding="utf-8")
    original_codex = (ws / CODEX_REL).read_text(encoding="utf-8")
    _deploy_sp(ws, sources)
    _withdraw_sp(ws, sources)
    assert _settings(ws) == {"env": {"A": "1"}}
    assert (ws / CODEX_REL).read_text(encoding="utf-8") == original_codex


def test_system_prompt_withdrawal_round_trips_codex_table_only_file(ws, sources):
    _prompt_source(sources)
    (ws / ".codex").mkdir()
    original = '[mcp_servers.x]\nurl = "u"\n'
    (ws / CODEX_REL).write_text(original, encoding="utf-8")
    _deploy_sp(ws, sources)
    _withdraw_sp(ws, sources)
    assert (ws / CODEX_REL).read_text(encoding="utf-8") == original


def test_system_prompt_withdrawal_never_touches_handwritten(ws, sources):
    files = {
        ".claude/agents/mine.md": QUOTES_BANNER,
        SETTINGS_REL: json.dumps({"agent": "mine", "outputStyle": "mine"}),
        CODEX_REL: 'model_instructions_file = "mine.md"\n',
        CODEX_PROMPT_REL: "hand-written instructions",
        AGY_REL: QUOTES_BANNER,
    }
    for rel, text in files.items():
        (ws / rel).parent.mkdir(parents=True, exist_ok=True)
        (ws / rel).write_text(text, encoding="utf-8")

    report = _withdraw_sp(ws, sources)

    assert report["deployed"]["system_prompt_withdrawn"] == []
    assert report["deployed"]["system_prompt_written"] == []
    for rel, text in files.items():
        assert (ws / rel).read_text(encoding="utf-8") == text


# --- mcp_servers -------------------------------------------------------------

CLAUDE_MCP_REL = ".mcp.json"
AGY_MCP_REL = ".agents/mcp_config.json"
MCP_RELS = (CLAUDE_MCP_REL, CODEX_REL, AGY_MCP_REL)
URL = "http://localhost:24842"
MCP_BANNER = f"  # {GENERATED_BANNER} (mcp_servers)"


def _deploy_mcp(ws, sources, servers):
    manifest = _manifest(mcp_servers=servers)
    return _install(ws, manifest, _ws_folders(sources))


def _mcp_of(ws: Path) -> list[dict]:
    """The servers of Claude Code, Codex and Antigravity."""
    return [
        json.loads((ws / CLAUDE_MCP_REL).read_text(encoding="utf-8"))["mcpServers"],
        tomllib.loads((ws / CODEX_REL).read_text(encoding="utf-8"))["mcp_servers"],
        json.loads((ws / AGY_MCP_REL).read_text(encoding="utf-8"))["mcpServers"],
    ]


def test_mcp_servers_reach_three_clients(ws, sources):
    report = _deploy_mcp(ws, sources, {"stardew": {"url": URL}})
    assert _mcp_of(ws) == [
        {"stardew": {"type": "http", "url": URL}}, {"stardew": {"url": URL}}, {"stardew": {"url": URL}},
    ]
    assert (ws / CODEX_REL).read_text(encoding="utf-8") == (
        f'[mcp_servers.stardew]{MCP_BANNER}\nurl = "{URL}"\n'
    )
    assert sorted(p.relative_to(ws).as_posix() for p in ws.rglob("*") if p.is_file()) == sorted(MCP_RELS)
    assert all(_mode(ws / rel) == mode_here(0o644) for rel in MCP_RELS)
    assert report["deployed"]["mcp_servers_deployed"] == ["stardew"]
    assert report["deployed"]["mcp_servers_pruned"] == []
    assert report["warnings"] == report["errors"] == []


def test_mcp_servers_add_change_and_remove(ws, sources):
    _deploy_mcp(ws, sources, {"a": {"url": "http://a"}, "b": {"url": "http://b"}})
    report = _deploy_mcp(ws, sources, {"c": {"url": "http://c"}, "b": {"url": "http://b2"}})
    for servers in _mcp_of(ws):
        assert {name: server["url"] for name, server in servers.items()} == {
            "b": "http://b2", "c": "http://c",
        }
    assert report["deployed"]["mcp_servers_deployed"] == ["c", "b"]
    assert report["deployed"]["mcp_servers_pruned"] == ["a"]


def test_mcp_servers_redeploy_touches_nothing(ws, sources):
    servers = {"a": {"url": "http://a"}, "b": {"url": "http://b"}}
    _deploy_mcp(ws, sources, servers)
    before = [(ws / rel).stat().st_mtime_ns for rel in MCP_RELS]
    _deploy_mcp(ws, sources, servers)
    assert [(ws / rel).stat().st_mtime_ns for rel in MCP_RELS] == before


def _handwritten_mcp(ws: Path) -> dict[str, str]:
    files = {
        CLAUDE_MCP_REL: '{"mcpServers": {"mine": {"command": "npx"}}, "note": 1}',
        CODEX_REL: 'model = "gpt-5"\n\n[mcp_servers.mine]\ncommand = "npx"\n',
        AGY_MCP_REL: '{"mcpServers": {"mine": {"url": "http://mine"}}}',
    }
    for rel, text in files.items():
        (ws / rel).parent.mkdir(parents=True, exist_ok=True)
        (ws / rel).write_text(text, encoding="utf-8")
    return files


def test_mcp_servers_absent_is_noop_even_after_a_deploy_with_the_key(ws, sources):
    files = _handwritten_mcp(ws)
    report = _deploy_mcp(ws, sources, None)
    assert {rel: (ws / rel).read_text(encoding="utf-8") for rel in files} == files
    assert report["deployed"]["mcp_servers_deployed"] == []
    assert report["deployed"]["mcp_servers_pruned"] == []

    _deploy_mcp(ws, sources, {"stardew": {"url": URL}})
    deployed = {rel: (ws / rel).read_bytes() for rel in MCP_RELS}
    _deploy_mcp(ws, sources, None)
    assert {rel: (ws / rel).read_bytes() for rel in MCP_RELS} == deployed


def test_mcp_servers_empty_set_removes_every_server(ws, sources):
    _handwritten_mcp(ws)
    report = _deploy_mcp(ws, sources, {})
    assert not (ws / CLAUDE_MCP_REL).exists()
    assert not (ws / AGY_MCP_REL).exists()
    assert tomllib.loads((ws / CODEX_REL).read_text(encoding="utf-8")) == {"model": "gpt-5"}
    assert report["deployed"]["mcp_servers_pruned"] == ["mine"]


def test_mcp_servers_empty_set_removes_a_codex_folder_that_held_only_servers(ws, sources):
    _deploy_mcp(ws, sources, {"stardew": {"url": URL}})
    _deploy_mcp(ws, sources, {})
    assert not (ws / ".codex").exists()


def test_mcp_servers_own_the_whole_json_files(ws, sources):
    _handwritten_mcp(ws)
    (ws / AGY_MCP_REL).write_text("{ broken", encoding="utf-8")
    report = _deploy_mcp(ws, sources, {"stardew": {"url": URL}})
    assert json.loads((ws / CLAUDE_MCP_REL).read_text(encoding="utf-8")) == {
        "mcpServers": {"stardew": {"type": "http", "url": URL}}
    }
    assert json.loads((ws / AGY_MCP_REL).read_text(encoding="utf-8")) == {
        "mcpServers": {"stardew": {"url": URL}}
    }
    assert report["deployed"]["mcp_servers_pruned"] == ["mine"]


def test_mcp_servers_keep_the_formatting_of_a_file_with_the_right_data(ws, sources):
    text = '{ "mcpServers": { "stardew": { "url": "%s", "type": "http" } } }' % URL
    (ws / CLAUDE_MCP_REL).write_text(text, encoding="utf-8")
    _deploy_mcp(ws, sources, {"stardew": {"url": URL}})
    assert (ws / CLAUDE_MCP_REL).read_text(encoding="utf-8") == text


@pytest.mark.parametrize("name, server, problem", [
    ("", {"url": URL}, "name"),
    ("a b", {"url": URL}, "name"),
    ("имя", {"url": URL}, "name"),
    ("x\n", {"url": URL}, "name"),
    ("x", URL, "object"),
    ("x", {}, "url"),
    ("x", {"url": " "}, "url"),
    ("x", {"url": 7}, "url"),
    ("x", {"url": URL, "headers": {}}, "headers"),
    ("x", {"command": "npx"}, "command"),
])
def test_mcp_servers_unusable_entry_is_skipped_with_a_warning(ws, sources, name, server, problem):
    _deploy_mcp(ws, sources, {"x": {"url": "http://old"}})
    report = _deploy_mcp(ws, sources, {name: server, "good_1-A": {"url": URL}})
    assert [set(servers) for servers in _mcp_of(ws)] == [{"good_1-A"}] * 3
    [warning] = report["warnings"]
    assert warning.startswith(f"mcp_servers: {name}: ") and warning.endswith("; skipped")
    assert problem in warning
    assert report["deployed"]["mcp_servers_pruned"] == ["x"]


@pytest.mark.parametrize("rel", MCP_RELS)
def test_mcp_servers_do_not_follow_a_symlink(ws, sources, tmp_path, rel):
    outside = tmp_path / "outside"
    outside.write_text("{}" if rel != CODEX_REL else "", encoding="utf-8")
    before = outside.read_text(encoding="utf-8")
    (ws / rel).parent.mkdir(parents=True, exist_ok=True)
    (ws / rel).symlink_to(outside)
    for servers in ({"stardew": {"url": URL}}, {}):
        report = _deploy_mcp(ws, sources, servers)
        assert (ws / rel).is_symlink()
        assert outside.read_text(encoding="utf-8") == before
        assert report["errors"] == [_symlink_error(rel)]


def test_mcp_servers_and_the_codex_prompt_share_config_toml(ws, sources):
    _prompt_source(sources)
    (ws / ".codex").mkdir()
    (ws / CODEX_REL).write_text("[features]\nx = true\n", encoding="utf-8")
    manifest = _manifest(mcp_servers={"stardew": {"url": URL}})
    for _ in range(2):
        _install(ws, manifest, _ws_folders(sources), agent="game-master")
        assert tomllib.loads((ws / CODEX_REL).read_text(encoding="utf-8")) == {
            "model_instructions_file": "duet-instructions.md",
            "features": {"x": True},
            "mcp_servers": {"stardew": {"url": URL}},
        }
    _deploy_mcp(ws, sources, {})
    assert (ws / CODEX_REL).read_text(encoding="utf-8").rstrip() == "[features]\nx = true"


# Layout → (config.toml, declared servers). Every comment must survive.
TOML_LAYOUTS = {
    "lost banner": ('[mcp_servers.s]\nurl = "http://s"\n\n[features]\nx = true\n', {"s": "http://s"}),
    "fields and approvals": (
        '[mcp_servers.s]\nurl = "http://old"\nenabled_tools = ["a"]\n\n'
        '[mcp_servers.s.tools.probe]\napproval_mode = "approve"\n\n# flags\n[features]\nx = true\n',
        {"s": "http://s"},
    ),
    "only approvals": ('[mcp_servers.s.tools.t]\napproval_mode = "approve"\n', {"s": "http://s"}),
    "comments at the end": ('[mcp_servers.o]\nurl = "http://o"\n\n# [profiles.work]\n# model = "x"\n', {}),
    "out of order": (
        '[mcp_servers.a]\nurl = "http://a"\n\n[features]\n# keep me\nx = true\n\n'
        '[mcp_servers.b]\nurl = "http://b"\n',
        {"b": "http://b2", "c": "http://c"},
    ),
    "local server": (
        '[mcp_servers.s]\ncommand = "npx"\n[mcp_servers.s.env]\nK = "v"\n\n# tail\n[features]\nx = true\n',
        {"s": "http://s"},
    ),
    "bare parent table": ('[mcp_servers]\n\n[mcp_servers.o]\nurl = "x"\n', {"s": "http://s"}),
    "quoted name": ('[mcp_servers."a b"]\nurl = "x"\n[mcp_servers."a b".tools.t]\nq = 1\n[y]\nz = 1\n', {}),
    "crlf": ('# c\r\n[mcp_servers.o]\r\nurl = "x"\r\n\r\n# about\r\n[features]\r\nx = true\r\n', {"s": "u"}),
    "no newline at the end": ("[features]\nx = true", {"s": "http://s"}),
}


@pytest.mark.parametrize("text, servers", TOML_LAYOUTS.values(), ids=TOML_LAYOUTS)
def test_mcp_tables_are_replaced_and_the_rest_of_config_toml_stays(ws, sources, text, servers):
    (ws / ".codex").mkdir()
    (ws / CODEX_REL).write_bytes(text.encode("utf-8"))
    declared = {name: {"url": url} for name, url in servers.items()}
    assert _deploy_mcp(ws, sources, declared)["warnings"] == []

    out = (ws / CODEX_REL).read_bytes().decode("utf-8")
    expected = {k: v for k, v in tomllib.loads(text).items() if k != "mcp_servers"}
    assert tomllib.loads(out) == (expected | {"mcp_servers": declared} if declared else expected)
    assert out.count(MCP_BANNER) == len(declared)
    assert ("\r\n" in out) is ("\r\n" in text)
    assert out.count("\r\n") in (0, out.count("\n"))
    for line, following in zip(text.splitlines(), [*text.splitlines()[1:], ""]):
        if line.startswith("#"):
            assert line in out.splitlines()
            if following and not following.startswith("[mcp_servers"):
                assert out.splitlines()[out.splitlines().index(line) + 1] == following

    _deploy_mcp(ws, sources, declared)
    assert (ws / CODEX_REL).read_bytes().decode("utf-8") == out


@pytest.mark.parametrize("text", [
    'mcp_servers = { a = { url = "http://a" } }\n[features]\nx = true\n',
    'mcp_servers.a.url = "http://a"\nfoo = 1\n',
    '[a]\nnote = """\n[mcp_servers.fake]\nurl = "x"\n"""\n',
    "= broken",
])
def test_mcp_tables_that_cannot_be_edited_safely_are_left_untouched(ws, sources, text):
    (ws / ".codex").mkdir()
    (ws / CODEX_REL).write_text(text, encoding="utf-8")
    report = _deploy_mcp(ws, sources, {"b": {"url": "http://b"}})
    assert (ws / CODEX_REL).read_text(encoding="utf-8") == text
    [warning] = report["warnings"]
    assert warning.startswith("mcp_servers: ") and "config.toml" in warning
    # the other clients still get the server
    assert report["deployed"]["mcp_servers_deployed"] == ["b"]


def test_mcp_tables_random_layouts():
    """Whatever the order of sections, the edit gives exactly the declared
    servers, keeps each comment above its section, and is stable."""
    sections = [
        "[features]\nx = true", '[profiles.a]\nmodel = "m"', "[[hooks.Stop]]\nk = 1",
        '[projects."/a b/ц"]\ntrust_level = "trusted"', "[arr]\nv = [\n  1,\n  2,\n]",
    ]
    tables = [
        '[mcp_servers.s]\nurl = "http://s"\nenabled = false',
        '[mcp_servers.s.tools.t]\napproval_mode = "approve"',
        '[mcp_servers.o]\ncommand = "npx"', '[mcp_servers.o.env]\nK = "v"',
        '[mcp_servers."q q"]\nurl = "http://q"',
        f'[mcp_servers.n]{MCP_BANNER}\nurl = "http://n"',
    ]
    rnd = random.Random(7)
    for _ in range(2000):
        kept = rnd.sample(sections, rnd.randint(1, 4))
        blocks = [f"# about {s.splitlines()[0]}\n{s}" for s in kept]
        blocks += rnd.sample(tables, rnd.randint(0, 4))
        rnd.shuffle(blocks)
        text = 'model = "gpt-5"\n\n' + "\n\n".join(blocks) + "\n"
        servers = rnd.choice([{}, {"s": "http://s2"}, {"n": "http://n"}, {"o": "u", "s": "v"}])
        try:
            data = tomllib.loads(text)
        except tomllib.TOMLDecodeError:
            continue  # a sub-table before its array of tables, or the like
        data.pop("mcp_servers", None)
        if servers:
            data["mcp_servers"] = {name: {"url": url} for name, url in servers.items()}
        out = deploy_module._edit_mcp_tables(text, servers)
        assert tomllib.loads(out) == data
        assert all(f"# about {s.splitlines()[0]}\n{s}" in out for s in kept)
        assert deploy_module._edit_mcp_tables(out, servers) == out


# --- Antigravity: symlinks lead out of the workspace --------------------------

def _foreign_generated_agent(tmp_path: Path) -> Path:
    """A generated agent of another workspace, as a symlink target."""
    other = tmp_path / "other-workspace/.agents/agents/shared"
    other.mkdir(parents=True)
    agent = other / "agent.md"
    agent.write_text(f"---\nname: shared\n---\n<!-- {GENERATED_BANNER} from @X/y.md -->\nbody\n", encoding="utf-8")
    return agent


def test_system_prompt_agy_withdrawal_does_not_follow_agent_dir_symlink(ws, sources, tmp_path):
    foreign = _foreign_generated_agent(tmp_path)
    (ws / ".agents/agents").mkdir(parents=True)
    (ws / ".agents/agents/shared").symlink_to(foreign.parent, target_is_directory=True)

    report = _withdraw_sp(ws, sources)

    assert foreign.is_file()
    assert (ws / ".agents/agents/shared").is_symlink()
    assert report["deployed"]["system_prompt_withdrawn"] == []
    assert report["errors"] and ".agents/agents/shared" in report["errors"][0]


def test_system_prompt_agy_rename_does_not_follow_agent_file_symlink(ws, sources, tmp_path):
    foreign = _foreign_generated_agent(tmp_path)
    (ws / ".agents/agents/shared").mkdir(parents=True)
    (ws / ".agents/agents/shared/agent.md").symlink_to(foreign)
    _prompt_source(sources)

    report = _deploy_sp(ws, sources)

    assert foreign.is_file()
    assert (ws / ".agents/agents/shared/agent.md").is_symlink()
    assert any(".agents/agents/shared/agent.md" in e for e in report["errors"])
    assert (ws / AGY_REL).is_file()


@pytest.mark.parametrize("linked", [".agents", ".agents/agents"])
def test_system_prompt_agy_symlinked_root_is_left_alone(ws, sources, tmp_path, linked):
    foreign = _foreign_generated_agent(tmp_path)
    # The link stands where the workspace's own agents root would be and
    # resolves onto the other workspace's agents.
    target = foreign.parent.parent if linked == ".agents/agents" else foreign.parent.parent.parent
    (ws / linked).parent.mkdir(parents=True, exist_ok=True)
    (ws / linked).symlink_to(target, target_is_directory=True)
    _prompt_source(sources)

    report = _deploy_sp(ws, sources)
    assert AGY_REL not in report["deployed"]["system_prompt_written"]
    assert any("symlink" in e for e in report["errors"])
    assert not (target / "game-master").exists() and not (target / "agents/game-master").exists()
    assert (ws / AGENT_REL).is_file()  # the other clients still deploy

    report = _withdraw_sp(ws, sources)
    assert foreign.is_file()
    assert (ws / linked).is_symlink()
    assert report["errors"] == [_symlink_error(linked)]


def test_system_prompt_agy_symlinked_agent_dir_is_not_written_through(ws, sources, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (ws / ".agents/agents").mkdir(parents=True)
    (ws / ".agents/agents/game-master").symlink_to(elsewhere, target_is_directory=True)
    _prompt_source(sources)

    report = _deploy_sp(ws, sources)

    assert list(elsewhere.iterdir()) == []
    assert AGY_REL not in report["deployed"]["system_prompt_written"]
    assert any("symlink" in e for e in report["errors"])


# --- the deploy never follows a symlink in the workspace folder ---------------
#
# Each symlink found on a path the deploy would write, replace, move or delete
# is left as it is and reported once in the result's `errors`; the other
# targets still deploy.

def _symlink_error(rel: str) -> str:
    return (
        f"symlink: {rel} — Duet does not follow symlinks in a project folder; "
        "the link and what lies behind it were left untouched"
    )


def _foreign_dir(tmp_path: Path, name: str = "elsewhere") -> Path:
    d = tmp_path / name
    d.mkdir()
    return d


def test_errors_empty_without_symlinks(ws, sources):
    _make_skill(sources, "alpha")
    _prompt_source(sources)
    report = _install(ws, _manifest(skills=["@Src/alpha"]), _ws_folders(sources), agent="game-master")
    assert report["errors"] == []


def test_symlinked_claude_dir_is_one_error_and_other_clients_deploy(ws, sources, tmp_path):
    outside = _foreign_dir(tmp_path)
    (ws / ".claude").symlink_to(outside, target_is_directory=True)
    _make_skill(sources, "alpha")
    _prompt_source(sources)

    report = _install(ws, _manifest(skills=["@Src/alpha"]), _ws_folders(sources), agent="game-master")

    assert list(outside.iterdir()) == []
    assert report["errors"] == [_symlink_error(".claude")]
    assert report["deployed"]["skills_deployed"] == []
    assert report["deployed"]["agents_skills_deployed"] == ["alpha"]
    assert set(report["deployed"]["system_prompt_written"]) == {CODEX_PROMPT_REL, CODEX_REL, AGY_REL}


def test_expired_agents_behind_a_symlinked_agents_dir_are_kept(ws, sources, tmp_path):
    other = tmp_path / "other-workspace/.claude/agents"
    other.mkdir(parents=True)
    foreign = other / "theirs.md"
    foreign.write_text(_agent("theirs", retired="2020-01-01"), encoding="utf-8")
    (ws / ".claude").mkdir()
    (ws / ".claude/agents").symlink_to(other, target_is_directory=True)

    report = _withdraw_sp(ws, sources)

    assert foreign.is_file()
    assert report["deployed"]["system_prompt_withdrawn"] == []
    assert report["errors"] == [_symlink_error(".claude/agents")]


def test_symlinked_agent_of_the_user_is_neither_deleted_nor_reported(ws, sources, tmp_path):
    foreign = _foreign_dir(tmp_path) / "theirs.md"
    foreign.write_text(_agent("theirs", retired="2020-01-01"), encoding="utf-8")
    (ws / ".claude/agents").mkdir(parents=True)
    (ws / ".claude/agents/theirs.md").symlink_to(foreign)
    _prompt_source(sources)

    report = _deploy_sp(ws, sources)

    assert (ws / ".claude/agents/theirs.md").is_symlink()
    assert foreign.is_file()
    assert report["errors"] == []
    assert (ws / AGENT_REL).is_file()


def test_selected_symlinked_agent_of_the_user_is_neither_retired_nor_reported(ws, sources, tmp_path):
    foreign = _foreign_dir(tmp_path) / "theirs.md"
    foreign.write_text(_agent("theirs"), encoding="utf-8")
    before = foreign.read_text(encoding="utf-8")
    (ws / ".claude/agents").mkdir(parents=True)
    (ws / ".claude/agents/theirs.md").symlink_to(foreign)
    (ws / SETTINGS_REL).write_text('{"agent": "theirs"}', encoding="utf-8")

    assert _withdraw_sp(ws, sources)["errors"] == []
    assert _settings(ws) == {"agent": "theirs"}

    _prompt_source(sources)
    assert _deploy_sp(ws, sources)["errors"] == []
    assert _settings(ws) == {"agent": "game-master"}
    assert (ws / ".claude/agents/theirs.md").is_symlink()
    assert foreign.read_text(encoding="utf-8") == before


@pytest.mark.parametrize("rel", [AGENT_REL, CODEX_PROMPT_REL, AGENT_REL + ".bak"])
def test_managed_file_symlink_is_not_replaced(ws, sources, tmp_path, rel):
    target = _foreign_dir(tmp_path) / "file.md"
    target.write_text("someone else's", encoding="utf-8")
    (ws / rel).parent.mkdir(parents=True, exist_ok=True)
    (ws / rel).symlink_to(target)
    _prompt_source(sources)

    report = _deploy_sp(ws, sources)

    assert (ws / rel).is_symlink()
    assert target.read_text(encoding="utf-8") == "someone else's"
    assert report["errors"] == [_symlink_error(rel)]
    # A client's key is set only when its prompt file was written.
    written = report["deployed"]["system_prompt_written"]
    assert (SETTINGS_REL in written) is (rel == CODEX_PROMPT_REL)
    assert (CODEX_REL in written) is (rel != CODEX_PROMPT_REL)


@pytest.mark.parametrize("rel", [SETTINGS_REL, CODEX_REL])
def test_shared_config_symlink_is_neither_edited_nor_removed(ws, sources, tmp_path, rel):
    target = _foreign_dir(tmp_path) / "config"
    original = '{"agent": "game-master"}' if rel == SETTINGS_REL else (
        'model_instructions_file = "duet-instructions.md"\n'
    )
    target.write_text(original, encoding="utf-8")
    (ws / rel).parent.mkdir(parents=True, exist_ok=True)
    (ws / rel).symlink_to(target)
    _prompt_source(sources)

    for report in (_deploy_sp(ws, sources), _withdraw_sp(ws, sources)):
        assert (ws / rel).is_symlink()
        assert target.read_text(encoding="utf-8") == original
        assert _symlink_error(rel) in report["errors"]


def test_codex_withdrawal_does_not_remove_symlinked_instructions(ws, sources, tmp_path):
    foreign = _foreign_dir(tmp_path) / "instructions.md"
    foreign.write_text(BANNER_LINE, encoding="utf-8")
    (ws / CODEX_PROMPT_REL).parent.mkdir(parents=True)
    (ws / CODEX_PROMPT_REL).symlink_to(foreign)

    report = _withdraw_sp(ws, sources)

    assert (ws / CODEX_PROMPT_REL).is_symlink()
    assert report["deployed"]["system_prompt_withdrawn"] == []
    assert report["errors"] == [_symlink_error(CODEX_PROMPT_REL)]


def test_skills_symlinked_target_root_is_left_alone(ws, sources, tmp_path):
    outside = _foreign_dir(tmp_path)
    (outside / "theirs").mkdir()
    (ws / ".agents").mkdir()
    (ws / ".agents/skills").symlink_to(outside, target_is_directory=True)
    _make_skill(sources, "alpha")

    report = _install(ws, _manifest(skills=["@Src/alpha"]), _ws_folders(sources))

    assert sorted(p.name for p in outside.iterdir()) == ["theirs"]
    assert report["deployed"]["agents_skills_deployed"] == []
    assert report["deployed"]["skills_deployed"] == ["alpha"]
    assert report["errors"] == [_symlink_error(".agents/skills")]


def test_skills_prune_does_not_move_symlinked_skill(ws, sources, tmp_path):
    outside = _foreign_dir(tmp_path)
    (outside / "SKILL.md").write_text("theirs", encoding="utf-8")
    (ws / ".claude/skills").mkdir(parents=True)
    (ws / ".claude/skills/linked").symlink_to(outside, target_is_directory=True)

    report = _install(ws, _manifest(skills=[]), _ws_folders(sources))

    assert (ws / ".claude/skills/linked").is_symlink()
    assert (outside / "SKILL.md").is_file()
    assert report["deployed"]["skills_pruned"] == []
    assert report["errors"] == [_symlink_error(".claude/skills/linked")]


def test_skills_prune_does_not_move_into_symlinked_backup(ws, sources, tmp_path):
    outside = _foreign_dir(tmp_path)
    _make_skill(sources, "alpha")
    _install(ws, _manifest(skills=["@Src/alpha"]), _ws_folders(sources))
    (ws / ".claude/skills/.pruned").mkdir()
    (ws / ".claude/skills/.pruned/alpha").symlink_to(outside, target_is_directory=True)

    report = _install(ws, _manifest(skills=[]), _ws_folders(sources))

    assert list(outside.iterdir()) == []
    assert (ws / ".claude/skills/alpha/SKILL.md").is_file()
    assert report["deployed"]["skills_pruned"] == []
    assert _symlink_error(".claude/skills/.pruned/alpha") in report["errors"]


def test_skills_prune_keeps_backup_holding_a_symlink(ws, sources, tmp_path):
    outside = _foreign_dir(tmp_path)
    (outside / "keep.txt").write_text("theirs", encoding="utf-8")
    _make_skill(sources, "alpha")
    _install(ws, _manifest(skills=["@Src/alpha"]), _ws_folders(sources))
    old_backup = ws / ".claude/skills/.pruned/alpha"
    old_backup.mkdir(parents=True)
    (old_backup / "link").symlink_to(outside, target_is_directory=True)

    report = _install(ws, _manifest(skills=[]), _ws_folders(sources))

    assert (old_backup / "link").is_symlink()
    assert (outside / "keep.txt").is_file()
    assert (ws / ".claude/skills/alpha").is_dir()
    assert _symlink_error(".claude/skills/.pruned/alpha/link") in report["errors"]


def test_mirror_leaves_symlinks_inside_a_deployed_skill(ws, sources, tmp_path):
    outside = _foreign_dir(tmp_path)
    (outside / "f.txt").write_text("theirs", encoding="utf-8")
    skill = _make_skill(sources, "alpha")
    (skill / "nested").mkdir()
    (skill / "nested/f.txt").write_text("ours", encoding="utf-8")
    _install(ws, _manifest(skills=["@Src/alpha"]), _ws_folders(sources))
    out = ws / ".claude/skills/alpha"
    # A link where the source has a directory, and one where it has nothing.
    os.chmod(out / "nested/f.txt", 0o644)
    shutil.rmtree(out / "nested")
    (out / "nested").symlink_to(outside, target_is_directory=True)
    (out / "stale").mkdir()
    (out / "stale/link").symlink_to(outside / "f.txt")

    report = _install(ws, _manifest(skills=["@Src/alpha"]), _ws_folders(sources))

    assert (out / "nested").is_symlink()
    assert (outside / "f.txt").read_text(encoding="utf-8") == "theirs"
    assert (out / "stale/link").is_symlink()
    assert sorted(report["errors"]) == sorted([
        _symlink_error(".claude/skills/alpha/nested"),
        _symlink_error(".claude/skills/alpha/stale/link"),
    ])
    # the rest of the skill is still mirrored
    assert (out / "SKILL.md").is_file()


@pytest.mark.parametrize("rel", [AGENT_REL, CODEX_PROMPT_REL, AGY_REL])
def test_managed_write_does_not_follow_a_symlinked_tmp_name(ws, sources, tmp_path, rel):
    # A fixed `<name>.tmp` beside the target once stood in for the temp file:
    # the write went through the link, and the link took the target's place.
    outside = _foreign_dir(tmp_path) / "keep.txt"
    outside.write_text("keep", encoding="utf-8")
    outside.chmod(0o644)
    tmp_link = ws / (rel + ".tmp")
    tmp_link.parent.mkdir(parents=True, exist_ok=True)
    tmp_link.symlink_to(outside)
    _prompt_source(sources)

    _deploy_sp(ws, sources)

    assert outside.read_text(encoding="utf-8") == "keep"
    assert _mode(outside) == mode_here(0o644)
    assert tmp_link.is_symlink()
    assert not (ws / rel).is_symlink()
    assert GENERATED_BANNER in (ws / rel).read_text(encoding="utf-8")
    assert _mode(ws / rel) == 0o444


def test_mirror_keeps_a_directory_holding_a_symlink_where_the_source_has_a_file(ws, sources, tmp_path):
    outside = _foreign_dir(tmp_path) / "f.txt"
    outside.write_text("theirs", encoding="utf-8")
    skill = _make_skill(sources, "alpha")
    (skill / "payload").write_text("now a file", encoding="utf-8")
    for root in (".claude", ".agents"):
        (ws / root / "skills/alpha/payload").mkdir(parents=True)
        (ws / root / "skills/alpha/payload/link").symlink_to(outside)

    report = _install(ws, _manifest(skills=["@Src/alpha"]), _ws_folders(sources))

    for root in (".claude", ".agents"):
        payload = ws / root / "skills/alpha/payload"
        assert payload.is_dir()
        assert (payload / "link").is_symlink()
        assert (ws / root / "skills/alpha/SKILL.md").is_file()
    assert outside.read_text(encoding="utf-8") == "theirs"
    assert sorted(report["errors"]) == sorted(
        _symlink_error(f"{root}/skills/alpha/payload/link") for root in (".claude", ".agents")
    )


def test_skills_prune_keeps_a_skill_holding_a_relative_symlink_in_place(ws, sources, tmp_path):
    # A relative link would point elsewhere one level deeper, inside `.pruned`.
    (ws.parent / "outside.txt").write_text("theirs", encoding="utf-8")
    _make_skill(sources, "alpha")
    _install(ws, _manifest(skills=["@Src/alpha"]), _ws_folders(sources))
    link = ws / ".claude/skills/alpha/link"
    link.symlink_to(Path("../../../../outside.txt"))  # a `Path`: Windows keeps a relative target as written
    assert link.read_text(encoding="utf-8") == "theirs"

    report = _install(ws, _manifest(skills=[]), _ws_folders(sources))

    assert link.is_symlink() and link.read_text(encoding="utf-8") == "theirs"
    assert not (ws / ".claude/skills/.pruned/alpha").exists()
    assert report["deployed"]["skills_pruned"] == []
    assert report["deployed"]["agents_skills_pruned"] == ["alpha"]
    assert report["errors"] == [_symlink_error(".claude/skills/alpha/link")]
