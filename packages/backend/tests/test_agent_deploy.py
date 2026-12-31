"""Bundle & agent-mode deployment: compile first, then install across Claude Code, Codex, Antigravity, and `.duet/modules/`.

`_install_project` takes the agent explicitly, so every mode of the installer is
tested in a project folder; the public `deploy_instructions` always installs
`GeneralPurpose` there.
"""

import json
import os
import stat
import tomllib
import unicodedata

import pytest

from duet.core.services.agent_build import collect_agent_dependencies, find_agent
from duet.core.services.agent_templates import AgentDeployError, AgentInstallError
from duet.core.services.deploy_instructions import (
    CLAUDE_DISALLOWED_TOOL,
    GENERATED_BANNER,
    _install_project,
    deploy_instructions,
)
from duet.core.services.manifest import read_manifest


def put(file, content):
    file.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        file.write_bytes(content)
    else:
        file.write_text(content, encoding="utf-8")
    return file


def lab_homes(ws, home):
    return {"Role": str(ws), "role": str(ws), "Library": str(home)}


def project_manifest(ws, **fields):
    """Write `context.json` with `fields` and read it back as the deploy would."""
    put(ws / "context.json", json.dumps({"version": 4, **fields}))
    errors = []
    manifest = read_manifest(ws, errors)
    if not manifest:
        raise AgentDeployError("context.json", errors[0]["description"])
    return manifest


def deploy_project(ws, home, **fields):
    """The public deploy of the lab's project folder."""
    return deploy_instructions(ws, project_manifest(ws, **fields), None, lab_homes(ws, home))


def general_purpose(write_agent, *, modules=('"@Library/instructions/core/modules/b"',), additive=True):
    write_agent(
        name="GeneralPurpose",
        modules=modules,
        extra_front=f"keep_coding_instructions: {'true' if additive else 'false'}\n",
        body="Partner layer.\n\n{{{duet.catalog}}}\n",
    )


@pytest.fixture
def agent_lab(tmp_path):
    ws, home = tmp_path / "workspace", tmp_path / "sources"
    homes = lab_homes(ws, home)
    put(ws / "INDEX.md", "---\nfolder-type: project\nname: Role\n---\n")
    bundle = home / "instructions/core"

    def write_agent(
        *,
        name="Role",
        modules=('"@Library/instructions/core/modules/a"', '"@Library/instructions/core/modules/b"'),
        extra_front="display: Сократ\nsettings:\n  enabled: false\nempty: []\n",
        body="{{agent.display}}\n{{> @Library/instructions/core/parts/H2-head.md}}\n\n{{{duet.catalog}}}\n",
    ):
        mods = "\n".join(f"  - {m}" for m in modules)
        mods_block = f"modules:\n{mods}\n" if modules else "modules: []\n"
        put(
            bundle / f"agents/{name}.md",
            f"---\nname: {name}\nicon: 🦉\ndescription: Role\n{mods_block}{extra_front}---\n{body}",
        )

    write_agent()
    put(
        bundle / "parts/H2-head.md",
        "---\nunused: metadata\n---\n## Heading\n{{> @Library/instructions/core/parts/TXT-nested.md}}\n---\nafter\n",
    )
    put(bundle / "parts/TXT-nested.md", "{{#provider.claude}}claude{{/provider.claude}}{{#provider.codex}}codex{{/provider.codex}}{{#provider.antigravity}}agy{{/provider.antigravity}}\n")
    for name in ("a", "b"):
        req = '\nrequires:\n  - "@Library/instructions/core/modules/b"' if name == "a" else ""
        cmd = '\ncommands:\n  - call: "!alpha"\n    summary: "Run alpha."' if name == "a" else ""
        put(
            bundle / f"modules/{name}/main.md",
            f"---\nread_when: use {name} & review{req}{cmd}\n---\n{name} body\n",
        )
        put(bundle / f"modules/{name}/parts/TXT-example.md", f"{name} body\n")
        put(bundle / f"modules/{name}/tests/test.py", "not installed")
        put(bundle / f"modules/{name}/spec/spec.md", "not installed")
    put(bundle / "modules/a/references/group/data.bin", bytes(range(256)))
    put(bundle / "modules/a/assets/template.txt", "asset {{kept_raw}}\n")
    put(bundle / "modules/a/scripts/check", b"raw {{not_a_template}}").chmod(0o755)
    (bundle / "modules/b/scripts/empty").mkdir(parents=True)
    put(home / "ordinary/SKILL.md", "# Unrendered {{as_written}}\n")
    put(home / "ordinary/tests/test.py", "excluded")

    def run(**overrides):
        """Install the named `agent` (none when absent) with the other fields as `context.json`.

        Without arguments: agent `Role` and skill `@Library/ordinary`.
        """
        fields = dict(overrides or {"agent": "Role", "skills": ["@Library/ordinary"]})
        agent = fields.pop("agent", None)
        manifest = project_manifest(ws, **fields)
        spec = find_agent(agent, homes) if agent else None
        return _install_project(ws, manifest, None, homes, spec)

    return ws, home, bundle, write_agent, run


def snapshot(ws):
    return {
        str(p.relative_to(ws)): (
            stat.S_IMODE(p.stat().st_mode),
            p.stat().st_mtime_ns,
            p.read_bytes() if p.is_file() else None,
        )
        for root in (".claude", ".codex", ".agents", ".duet", ".mcp.json", "AGENTS.override.md", ".duet-instructions.md")
        for p in ([ws / root, *(ws / root).rglob("*")] if (ws / root).is_dir() else [ws / root])
        if p.exists()
    }


def test_complete_build_and_idempotent_reinstall(agent_lab):
    ws, _, bundle, write_agent, run = agent_lab
    put(
        ws / ".duet/modules/legacy/SKILL.md",
        "<!-- AUTO-GENERATED by Duet from @Library/instructions/core/modules/legacy/main.md — edit the source, not this file -->\nlegacy copy\n",
    )
    report = run()
    assert report["mode"] == "agent" and not report["warnings"] and not report["errors"]
    assert report["deployed"]["modules_deployed"] == ["core:a", "core:b"]
    assert report["deployed"]["modules_pruned"] == ["legacy"]
    assert not (ws / ".duet/modules").exists()

    # Non-generated directories and `.pruned/` backups inside `.duet/modules/` are preserved untouched.
    put(ws / ".duet/modules/.pruned/old_backup/SKILL.md", "saved backup\n")
    put(ws / ".duet/modules/handwritten/SKILL.md", "# Handwritten\n")
    put(
        ws / ".duet/modules/generated/main.md",
        "<!-- AUTO-GENERATED by Duet from @Library/instructions/core/modules/generated/main.md -->\ngenerated\n",
    )
    report2 = run()
    assert report2["deployed"]["modules_pruned"] == ["generated"]
    assert (ws / ".duet/modules/.pruned/old_backup/SKILL.md").read_text(encoding="utf-8") == "saved backup\n"
    assert (ws / ".duet/modules/handwritten/SKILL.md").read_text(encoding="utf-8") == "# Handwritten\n"
    assert not (ws / ".duet/modules/generated").exists()
    # Clean up preserved fixtures before idempotency snapshot checks below.
    import shutil
    shutil.rmtree(ws / ".duet")

    # Standalone workspace skills install into `.claude/skills/` and `.agents/skills/`.
    for base in (".claude", ".agents"):
        assert "{{as_written}}" in (ws / base / "skills/ordinary/SKILL.md").read_text(encoding="utf-8")
        assert not (ws / base / "skills/ordinary/tests").exists()

    # Provider-specific Mustache rendering + inline catalog table (`{{{duet.catalog}}}`).
    expected_providers = {
        ".claude/agents/Role.md": "claude",
        ".codex/duet-instructions.md": "codex",
        ".agents/agents/Role/agent.md": "agy",
    }
    for rel, marker in expected_providers.items():
        text = (ws / rel).read_text(encoding="utf-8")
        assert "Сократ" in text and "@Library/instructions/core/agents/Role.md" in text
        assert f"## Heading\n{marker}\n---\nafter" in text and "unused: metadata" not in text
        assert "`core:a` | use a & review" in text and "`duet module load <bundle>:<module>`" in text
        assert "| `!help`, `!памятка` | Show the person a short card:" in text and "`!alpha`" in text

    assert json.loads((ws / ".claude/settings.json").read_text(encoding="utf-8")) == {"agent": "Role"}
    assert '"duet-instructions.md"' in (ws / ".codex/config.toml").read_text(encoding="utf-8")

    before = snapshot(ws)
    run()
    assert before == snapshot(ws)

    # Removing module `a` drops it from the catalog; standalone `ordinary` prunes into `.pruned/`.
    write_agent(modules=('"@Library/instructions/core/modules/b"',))
    run(agent="Role", skills=[])
    assert not (ws / ".duet/modules").exists()
    assert "`core:a`" not in (ws / ".claude/agents/Role.md").read_text(encoding="utf-8")
    assert (ws / ".claude/skills/.pruned/ordinary/SKILL.md").is_file()


def test_dual_deployment_of_skill_module_as_standalone_skill(agent_lab):
    ws, _, _, _, run = agent_lab
    # Module `a` requires `b`; deploying `a` as a standalone skill pulls `b` transitively!
    report = run(skills=["@Library/instructions/core/modules/a"])
    assert report["mode"] == "project" and not report["warnings"]
    for base in (".claude", ".agents"):
        assert (ws / base / "skills/a/SKILL.md").is_file()
        assert (ws / base / "skills/a/scripts/check").is_file()
        assert (ws / base / "skills/b/SKILL.md").is_file()


def test_keep_coding_instructions_additive_mode_and_codex_coexistence(agent_lab):
    ws, home, bundle, write_agent, run = agent_lab
    # Pre-existing user AGENTS.md in the project root (e.g. `@ДомоДел/AGENTS.md`).
    put(ws / "AGENTS.md", "# Existing Project Rules\nKeep user rules intact.\n")
    write_agent(
        name="GeneralPurpose",
        modules=('"@Library/instructions/core/modules/b"',),
        extra_front="keep_coding_instructions: true\n",
        body="Additive Duet layer.\n\n{{{duet.catalog}}}\n",
    )

    report = deploy_project(ws, home)
    assert report["mode"] == "agent" and not report["warnings"] and not report["errors"]

    # 1. Claude Code: `.claude/output-styles/GeneralPurpose.md` + `outputStyle` in settings.json.
    style_text = (ws / ".claude/output-styles/GeneralPurpose.md").read_text(encoding="utf-8")
    assert "keep-coding-instructions: true" in style_text
    assert "Additive Duet layer." in style_text
    assert "# Duet Intro\n" in style_text and "# Current Workspace\n" in style_text
    assert "You are working in project `@Role`." in style_text and "duet orient" in style_text
    assert json.loads((ws / ".claude/settings.json").read_text(encoding="utf-8")) == {
        "outputStyle": "GeneralPurpose",
        "permissions": {"deny": [CLAUDE_DISALLOWED_TOOL]},
    }
    assert not (ws / ".claude/agents/GeneralPurpose.md").exists()

    # 2. Codex: `.duet-instructions.md` + `AGENTS.override.md` preserving user `AGENTS.md`.
    assert (ws / "AGENTS.md").read_text(encoding="utf-8") == "# Existing Project Rules\nKeep user rules intact.\n"
    duet_layer = (ws / ".duet-instructions.md").read_text(encoding="utf-8")
    override = (ws / "AGENTS.override.md").read_text(encoding="utf-8")
    assert "Additive Duet layer." in duet_layer
    assert GENERATED_BANNER in override
    assert "# Existing Project Rules" in override and "Additive Duet layer." in override
    codex_cfg = tomllib.loads((ws / ".codex/config.toml").read_text(encoding="utf-8"))
    assert codex_cfg == {
        "project_doc_fallback_filenames": [".duet-instructions.md"],
        "project_doc_max_bytes": 131072,
    }
    assert "model_instructions_file" not in codex_cfg

    # 3. Antigravity: `excludeDefaultComponents: false`.
    agy_text = (ws / ".agents/agents/GeneralPurpose/agent.md").read_text(encoding="utf-8")
    assert "excludeDefaultComponents: false" in agy_text

    # Idempotent redeploy touches nothing.
    before = snapshot(ws)
    deploy_project(ws, home)
    assert snapshot(ws) == before

    # Switching from additive `GeneralPurpose` to replacement `Role` cleans additive artifacts
    # and leaves user `AGENTS.md` untouched.
    run(agent="Role")
    assert json.loads((ws / ".claude/settings.json").read_text(encoding="utf-8")) == {"agent": "Role"}
    assert not (ws / ".claude/output-styles/GeneralPurpose.md").exists()
    assert not (ws / "AGENTS.override.md").exists()
    assert not (ws / ".duet-instructions.md").exists()
    assert (ws / "AGENTS.md").read_text(encoding="utf-8") == "# Existing Project Rules\nKeep user rules intact.\n"
    assert tomllib.loads((ws / ".codex/config.toml").read_text(encoding="utf-8")) == {
        "model_instructions_file": "duet-instructions.md"
    }


def test_parts_filename_prefix_convention_enforced(agent_lab):
    ws, _, bundle, write_agent, run = agent_lab
    # 1. Missing prefix in `parts/` is rejected.
    put(bundle / "parts/unprefixed.md", "## Some section\n")
    write_agent(body="{{> @Library/instructions/core/parts/unprefixed.md}}\n")
    with pytest.raises(AgentDeployError, match="H2-|H3-|H4-|TXT-"):
        run()

    # 2. Wrong heading level (`H3-` starting with `## `) is rejected.
    put(bundle / "parts/H3-wrong.md", "## Actually H2\n")
    write_agent(body="{{> @Library/instructions/core/parts/H3-wrong.md}}\n")
    with pytest.raises(AgentDeployError, match="H3-"):
        run()

    # 3. `TXT-` starting with a Markdown heading is rejected.
    put(bundle / "parts/TXT-wrong.md", "## Has Heading\n")
    write_agent(body="{{> @Library/instructions/core/parts/TXT-wrong.md}}\n")
    with pytest.raises(AgentDeployError, match="TXT-"):
        run()
    assert not snapshot(ws)


def test_transitive_requires_closure_and_conflict_rejection(agent_lab):
    ws, home, bundle, write_agent, run = agent_lab
    # Module `a` declares `requires: ["@Library/instructions/core/modules/b"]`; omitting `b` transitively includes it.
    write_agent(modules=('"@Library/instructions/core/modules/a"',))
    report = run()
    assert report["mode"] == "agent"
    assert report["deployed"]["modules_deployed"] == ["core:a", "core:b"]
    prompt = (ws / ".claude/agents/Role.md").read_text(encoding="utf-8")
    assert "`core:a`" in prompt and "`core:b`" in prompt

    # Duplicate `core` bundle across two projects conflicts before write.
    second = home.parent / "second"
    put(second / "instructions/core/modules/b/main.md", "---\nread_when: wrong b\n---\nWrong b\n")
    manifest = project_manifest(ws)
    spec = find_agent("Role", {**lab_homes(ws, home), "Second": str(second)})
    write_agent(
        modules=(
            '"@Second/instructions/core/modules/b"',
            '"@Library/instructions/core/modules/a"',
        )
    )
    spec = find_agent("Role", {**lab_homes(ws, home), "Second": str(second)})
    with pytest.raises(AgentDeployError, match="duplicate instruction bundle"):
        _install_project(ws, manifest, None, {**lab_homes(ws, home), "Second": str(second)}, spec)


@pytest.mark.parametrize("old", [
    {"workspace_type": "agent"},
    {"system_prompt": "@Library/style.md"},
    {"default_agent": "Role"},
    {"agent": "Role"},
    {"agent": {"name": "Role", "workspace": "@Role"}},
])
def test_retired_manifest_keys_are_rejected(agent_lab, old):
    ws, home, _, write_agent, _ = agent_lab
    general_purpose(write_agent)
    with pytest.raises(AgentDeployError):
        deploy_project(ws, home, **old)
    assert not snapshot(ws)


USER_CLAUDE = {"agent": "Mine", "outputStyle": "Explanatory", "permissions": {"allow": ["Bash(ls)"]}}
STARDEW = {"stardew": {"url": "http://localhost:24842"}}


def install_role_over_user_settings(ws, write_agent, run):
    """A folder with the user's own Claude and Codex settings, then what a retired `"agent": "Role"` left there."""
    general_purpose(write_agent)
    put(ws / ".claude/settings.json", json.dumps(USER_CLAUDE))
    put(ws / ".claude/agents/Mine.md", "---\nname: Mine\ndescription: mine\n---\nHand-written.\n")
    put(ws / ".codex/config.toml", 'model = "o3"\nmodel_instructions_file = "mine.md"\n')
    run(agent="Role", skills=["@Library/ordinary"], mcp_servers=STARDEW)
    assert json.loads((ws / ".claude/settings.json").read_text(encoding="utf-8"))["agent"] == "Role"


def test_project_folder_moves_from_a_specialized_agent_to_general_purpose(agent_lab):
    ws, home, _, write_agent, run = agent_lab
    install_role_over_user_settings(ws, write_agent, run)

    report = deploy_project(ws, home, skills=["@Library/ordinary"], mcp_servers=STARDEW)
    assert report["mode"] == "agent" and not report["warnings"] and not report["errors"]

    # Claude Code: the output style is selected; the user's own agent is back, Role is retired, not deleted.
    assert json.loads((ws / ".claude/settings.json").read_text(encoding="utf-8")) == {
        "agent": "Mine",
        "outputStyle": "GeneralPurpose",
        "permissions": {"allow": ["Bash(ls)"], "deny": [CLAUDE_DISALLOWED_TOOL]},
    }
    assert (ws / ".claude/agents/Mine.md").read_text(encoding="utf-8").endswith("Hand-written.\n")
    assert "\nduet-retired: " in (ws / ".claude/agents/Role.md").read_text(encoding="utf-8")
    assert "Partner layer." in (ws / ".claude/output-styles/GeneralPurpose.md").read_text(encoding="utf-8")
    state = json.loads((ws / ".duet/prompt-state.json").read_text(encoding="utf-8"))
    assert state["claude"]["user_output_style"] == "Explanatory"

    # Codex: Role's replacing prompt is gone; the user's own instructions file is restored.
    assert tomllib.loads((ws / ".codex/config.toml").read_text(encoding="utf-8")) == {
        "model": "o3",
        "model_instructions_file": "mine.md",
        "project_doc_fallback_filenames": [".duet-instructions.md"],
        "project_doc_max_bytes": 131072,
        "mcp_servers": {"stardew": {"url": "http://localhost:24842"}},
    }
    assert not (ws / ".codex/duet-instructions.md").exists()
    assert "Partner layer." in (ws / ".duet-instructions.md").read_text(encoding="utf-8")

    # Antigravity and modules: only GeneralPurpose's own; no `.duet/modules` directory is written.
    assert sorted(p.name for p in (ws / ".agents/agents").iterdir()) == ["GeneralPurpose"]
    assert not (ws / ".duet/modules").exists()
    assert (ws / ".claude/skills/ordinary/SKILL.md").is_file()
    assert json.loads((ws / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"] == {
        "stardew": {"type": "http", "url": "http://localhost:24842"}
    }

    # The user's values survive the whole way: withdrawing restores what they had before Duet.
    deploy_project(ws, home, skills=["@Library/ordinary"], mcp_servers=STARDEW)
    run(skills=[], mcp_servers={})
    assert json.loads((ws / ".claude/settings.json").read_text(encoding="utf-8")) == USER_CLAUDE
    assert tomllib.loads((ws / ".codex/config.toml").read_text(encoding="utf-8")) == {
        "model": "o3",
        "model_instructions_file": "mine.md",
    }
    assert not (ws / ".duet/prompt-state.json").exists()


def test_second_deploy_after_the_move_to_general_purpose_changes_nothing(agent_lab):
    ws, home, _, write_agent, run = agent_lab
    install_role_over_user_settings(ws, write_agent, run)
    deploy_project(ws, home, skills=["@Library/ordinary"], mcp_servers=STARDEW)
    before = snapshot(ws)
    deploy_project(ws, home, skills=["@Library/ordinary"], mcp_servers=STARDEW)
    assert snapshot(ws) == before


def test_general_purpose_leaves_the_users_agent_key_to_the_user(agent_lab):
    """An additive prompt doesn't take `agent`'s place, so withdrawing it doesn't bring back
    an agent the user removed meanwhile."""
    ws, home, _, write_agent, run = agent_lab
    general_purpose(write_agent)
    put(ws / ".claude/settings.json", json.dumps({"agent": "Mine"}))
    put(ws / ".codex/config.toml", 'model_instructions_file = "mine.md"\n')
    deploy_project(ws, home)
    assert json.loads((ws / ".claude/settings.json").read_text(encoding="utf-8"))["agent"] == "Mine"
    assert tomllib.loads((ws / ".codex/config.toml").read_text(encoding="utf-8"))["model_instructions_file"] == "mine.md"
    assert not (ws / ".duet/prompt-state.json").exists()
    settings = json.loads((ws / ".claude/settings.json").read_text(encoding="utf-8"))
    del settings["agent"]
    put(ws / ".claude/settings.json", json.dumps(settings))
    put(ws / ".codex/config.toml", (ws / ".codex/config.toml").read_text(encoding="utf-8").replace(
        'model_instructions_file = "mine.md"\n', ""))
    run()  # a replacing agent selects both keys without taking a value of the user's
    run(skills=[])
    assert not (ws / ".claude/settings.json").exists()
    assert not (ws / ".codex/config.toml").exists()


def test_second_deploy_of_general_purpose_after_a_specialized_agent_changes_nothing(agent_lab):
    ws, home, _, write_agent, run = agent_lab
    general_purpose(write_agent)
    run()
    deploy_project(ws, home, skills=["@Library/ordinary"])
    before = snapshot(ws)
    deploy_project(ws, home, skills=["@Library/ordinary"])
    assert snapshot(ws) == before


@pytest.mark.parametrize("general_purpose_source", [None, "replacing"])
def test_project_folder_without_an_additive_general_purpose_fails_and_keeps_what_is_installed(
    agent_lab, general_purpose_source
):
    ws, home, _, write_agent, run = agent_lab
    run()
    if general_purpose_source == "replacing":
        general_purpose(write_agent, additive=False)
    before = snapshot(ws)
    with pytest.raises(AgentDeployError, match="GeneralPurpose"):
        deploy_project(ws, home, skills=["@Library/ordinary"])
    assert snapshot(ws) == before
    assert json.loads((ws / ".claude/settings.json").read_text(encoding="utf-8")) == {"agent": "Role"}


def test_project_folder_refuses_a_workspace_tab_and_its_section(agent_lab, tmp_path):
    ws, home, _, write_agent, _ = agent_lab
    general_purpose(write_agent)
    manifest = project_manifest(ws)
    with pytest.raises(AgentDeployError, match="workspace tab"):
        deploy_instructions(ws, manifest, None, lab_homes(ws, home), target=tmp_path / "tab")
    with pytest.raises(AgentDeployError, match="section"):
        deploy_instructions(ws, manifest, None, lab_homes(ws, home), section="# Workspace\n")
    assert not snapshot(ws)


def test_project_modules_are_not_installed_into_the_project_folder(agent_lab):
    ws, home, _, write_agent, _ = agent_lab
    general_purpose(write_agent)
    report = deploy_project(ws, home, modules=["@Library/instructions/core/modules/a"])
    assert report["deployed"]["modules_deployed"] == ["core:b"]
    assert not (ws / ".duet/modules").exists()
    for rel in (".claude/output-styles/GeneralPurpose.md", ".duet-instructions.md", ".agents/agents/GeneralPurpose/agent.md"):
        text = (ws / rel).read_text(encoding="utf-8")
        assert "`core:b`" in text and "`core:a`" not in text and "!alpha" not in text


def test_switch_modes_and_prune_old_set(agent_lab):
    ws, _, _, _, run = agent_lab
    put(
        ws / ".duet/modules/old/SKILL.md",
        "<!-- AUTO-GENERATED by Duet from @Library/instructions/core/modules/old/main.md -->\nlegacy\n",
    )
    run(skills=["@Library/ordinary"])
    assert not (ws / ".duet/modules").exists()
    run()
    run(skills=["@Library/ordinary"])
    assert not (ws / ".duet/modules").exists()
    assert not (ws / ".claude/settings.json").exists()
    assert "\nduet-retired: " in (ws / ".claude/agents/Role.md").read_text(encoding="utf-8")


def test_switch_to_another_agent_retires_the_old_agent(agent_lab):
    ws, _, _, write_agent, run = agent_lab
    run()
    write_agent(name="Other", modules=(), extra_front="", body="Other prompt\n")
    report = run(agent="Other")
    assert report["mode"] == "agent"
    assert json.loads((ws / ".claude/settings.json").read_text(encoding="utf-8")) == {"agent": "Other"}
    assert "\nduet-retired: " in (ws / ".claude/agents/Role.md").read_text(encoding="utf-8")
    run(agent="Role")
    assert json.loads((ws / ".claude/settings.json").read_text(encoding="utf-8")) == {"agent": "Role"}
    assert "duet-retired" not in (ws / ".claude/agents/Role.md").read_text(encoding="utf-8")


def test_mcp_servers_in_agent_mode(agent_lab):
    ws, _, bundle, _, run = agent_lab
    servers = {"stardew": {"url": "http://localhost:24842"}, "bad": {"command": "npx"}}
    report = run(agent="Role", mcp_servers=servers)
    assert report["mode"] == "agent"
    assert report["warnings"] == ["mcp_servers: bad: unknown fields: command; skipped"]
    assert report["deployed"]["mcp_servers_deployed"] == ["stardew"]
    claude = {"mcpServers": {"stardew": {"type": "http", "url": "http://localhost:24842"}}}
    assert json.loads((ws / ".mcp.json").read_text(encoding="utf-8")) == claude
    assert "[mcp_servers.stardew]" in (ws / ".codex/config.toml").read_text(encoding="utf-8")

    # A failed build changes nothing, `.mcp.json` included.
    put(bundle / "parts/H2-head.md", "## Heading\n{{oops}}")
    before = snapshot(ws)
    with pytest.raises(AgentDeployError):
        run(agent="Role", mcp_servers={})
    assert snapshot(ws) == before
    assert json.loads((ws / ".mcp.json").read_text(encoding="utf-8")) == claude


def test_unsafe_config_toml_leaves_warning_in_project_folder(agent_lab):
    ws, _, _, _, run = agent_lab
    put(ws / ".codex/config.toml", "mcp_servers = { a = { url = 'http://a' } }\n")
    report = run(agent="Role", mcp_servers={"stardew": {"url": "http://localhost:24842"}})
    assert any("config.toml" in w for w in report["warnings"])


def test_agent_mode_keeps_the_authors_fields_as_written(agent_lab):
    ws, _, bundle, _, run = agent_lab
    fields = 'initialPrompt: "1e3"\nplain: yes\ntools:\n  - "0o17"\ntext: |\n  last\n'
    put(bundle / "agents/Role.md", f"---\nname: Role\ndescription: Role\n{fields}---\nPrompt\n")
    run(agent="Role")
    text = (ws / ".claude/agents/Role.md").read_text(encoding="utf-8")
    assert text.startswith(
        f'---\nname: "Role"\ndescription: "Role"\n'
        f"disallowedTools: {CLAUDE_DISALLOWED_TOOL}\n{fields}---\n<!-- "
    )

    put(bundle / "agents/Role.md", "---\n{name: Role, model: opus}\n---\nPrompt\n")
    with pytest.raises(AgentDeployError, match="frontmatter layout"):
        run(agent="Role")
    assert (ws / ".claude/agents/Role.md").read_text(encoding="utf-8") == text


def test_agent_install_replaces_a_selected_symlinked_agent_of_the_user(agent_lab, tmp_path):
    ws, _, _, _, run = agent_lab
    mine = put(tmp_path / "shared/Mine.md", "---\nname: Mine\ndescription: d\n---\nMine")
    put(ws / ".claude/settings.json", '{"agent": "Mine"}')
    (ws / ".claude/agents").mkdir()
    (ws / ".claude/agents/Mine.md").symlink_to(mine)
    run()
    assert json.loads((ws / ".claude/settings.json").read_text(encoding="utf-8")) == {"agent": "Role"}
    assert (ws / ".claude/agents/Mine.md").is_symlink() and mine.read_text(encoding="utf-8").endswith("Mine")
    assert (ws / ".codex/duet-instructions.md").is_file()


def test_fence_inside_the_frontmatter_fails_before_install(agent_lab):
    ws, _, bundle, _, run = agent_lab
    put(bundle / "agents/Role.md", "---\nname: Role\ndescription: a---b\n---\nPrompt")
    with pytest.raises(AgentDeployError, match="---"):
        run(agent="Role", mcp_servers={"stardew": {"url": "http://localhost:24842"}})
    assert not snapshot(ws) and not (ws / ".mcp.json").exists()


@pytest.mark.parametrize(("source", "bad", "reason"), [
    ("modules/b/main.md", "# no metadata", "read_when"),
    ("modules/b/main.md", "---\nread_when: 123\n---\nHi", "read_when"),
    ("modules/b/main.md", "---\nread_when: ' '\n---\nHi", "read_when"),
    ("modules/b/main.md", "---\nread_when: [\n---\nHi", "frontmatter"),
    ("modules/b/main.md", "---\nread_when: x\n---\n", "empty module"),
    ("modules/b/main.md", "---\nread_when: x\n---\n{{agent.name}}", "renders no templates"),
    ("agents/Role.md", "---\nname: Other\n---\nHi", "must match filename stem"),
    ("agents/Role.md", "---\nname: Role\nskills: []\n---\nHi", "skills"),
    ("agents/Role.md", "---\nname: Role\n---\n{{#agent.missing}}x{{/agent.missing}}", "agent.missing"),
    ("agents/Role.md", "---\nname: Role\n---\n{{agent.name.upper}}", "agent.name.upper"),
    ("agents/Role.md", "---\nname: Role\nsettings:\n  enabled: false\n---\n{{#agent.settings.enabled}}{{> @Library/missing.md}}{{/agent.settings.enabled}}", "missing.md"),
    ("agents/Role.md", "---\nname: Role\n---\n{{> @Library/instructions/core/agents/Role.md}}", "partial cycle"),
    ("agents/Role.md", "---\nname: Role\n---\n{{> /absolute.md}}", "relative partial"),
    ("agents/Role.md", "---\nname: Role\n---\n{{#oops}}", "Mustache"),
    ("parts/H2-head.md", "## Heading\n{{oops}}", "undefined"),
])
def test_bad_last_input_preserves_entire_previous_deploy(agent_lab, source, bad, reason):
    ws, _, bundle, _, run = agent_lab
    run()
    before = snapshot(ws)
    put(bundle / source, bad)
    with pytest.raises(AgentDeployError, match=reason):
        run()
    assert snapshot(ws) == before


def test_scoped_strict_json_lookup(agent_lab):
    ws, _, bundle, _, run = agent_lab
    put(
        bundle / "agents/Role.md",
        '---\nname: Role\ndisplay: "R&D"\nempty: []\nzero: 0\nnil: null\ndict: {}\nrows:\n  - agent: {}\n  - name: row2\n---\n'
        "{{#agent.rows}}[{{agent.display}}]{{/agent.rows}}/"
        "{{#agent.empty}}{{bogus}}{{/agent.empty}}{{^agent.dict}}empty{{/agent.dict}}/"
        "{{agent.zero}}/{{agent.nil}}/{{agent.rows.1.name}}/{{{agent.display}}}",
    )
    run(agent="Role")
    assert "[R&D][R&D]/empty/0//row2/R&D" in (ws / ".claude/agents/Role.md").read_text(encoding="utf-8")


def test_asset_symlink_never_copied(agent_lab, tmp_path):
    ws, _, bundle, _, run = agent_lab
    (bundle / "modules/a/scripts/external").symlink_to(put(tmp_path / "outside", b"outside"))
    with pytest.raises(AgentDeployError, match="external"):
        run()
    assert not snapshot(ws)


def test_module_assets_can_include_test_examples_but_not_module_test_suite(agent_lab):
    ws, _, bundle, _, run = agent_lab
    put(bundle / "modules/a/scripts/__pycache__/cached.pyc", b"ignored")
    put(bundle / "modules/b/references/.pytest_cache/cache", "ignored")
    put(bundle / "modules/a/references/tests/sample", "example")
    run(agent=None, skills=["@Library/instructions/core/modules/a"])
    assert (ws / ".agents/skills/a/references/tests/sample").read_text(encoding="utf-8") == "example"
    assert not (ws / ".agents/skills/a/scripts/__pycache__").exists()
    assert not (ws / ".agents/skills/b/references/.pytest_cache").exists()


def test_two_module_paths_with_same_basename_from_distinct_bundles_coexist_in_catalog(agent_lab):
    ws, home, _, write_agent, run = agent_lab
    put(home / "instructions/other/modules/A/main.md", "---\nread_when: checking\n---\nModule")
    write_agent(
        modules=(
            '"@Library/instructions/core/modules/a"',
            '"@Library/instructions/core/modules/b"',
            '"@Library/instructions/other/modules/A"',
        )
    )
    report = run()
    assert report["deployed"]["modules_deployed"] == ["core:a", "core:b", "other:A"]


def test_module_dir_and_duet_provider_template_variables(agent_lab):
    ws, _, bundle, write_agent, run = agent_lab
    write_agent(
        modules=('"@Library/instructions/core/modules/b"',),
        body="Body {{#duet.provider.codex}}CODEX_ONLY{{/duet.provider.codex}}\n{{{duet.catalog}}}\n",
    )
    run()
    assert "CODEX_ONLY" in (ws / ".codex/duet-instructions.md").read_text(encoding="utf-8")
    assert "CODEX_ONLY" not in (ws / ".claude/agents/Role.md").read_text(encoding="utf-8")

    # Deploying a templated `main.md` as a standalone skill renders `duet.module_dir` to `.agents/skills/b`.
    put(
        bundle / "modules/b/main.md",
        "---\nread_when: run helper\n---\nRun `{{{duet.module_dir}}}/scripts/run.py` under `{{{duet.modules_root}}}`.\n",
    )
    run(agent=None, skills=["@Library/instructions/core/modules/b"])
    assert "`.agents/skills/b/scripts/run.py` under `.agents/skills`" in (
        ws / ".agents/skills/b/SKILL.md"
    ).read_text(encoding="utf-8")


def test_user_settings_preserved_and_restored_across_additive_agent_lifecycle(agent_lab):
    ws, _, _, write_agent, run = agent_lab
    pre_claude = {
        "outputStyle": "Explanatory",
        "permissions": {"deny": [CLAUDE_DISALLOWED_TOOL, "Bash(rm:*)"]},
    }
    pre_codex = (
        'project_doc_fallback_filenames = ["TEAM.md"]\n'
        "project_doc_max_bytes = 131072\n"
    )
    put(ws / ".claude/settings.json", json.dumps(pre_claude))
    put(ws / ".codex/config.toml", pre_codex)

    # 1. Agentless project deploy never touches user `project_doc_max_bytes = 131072` or user Claude settings.
    run(agent=None, skills=["@Library/ordinary"])
    assert json.loads((ws / ".claude/settings.json").read_text(encoding="utf-8")) == pre_claude
    assert (ws / ".codex/config.toml").read_text(encoding="utf-8") == pre_codex

    # 2. Hand-written `AGENTS.override.md` is never clobbered and produces an explicit warning.
    put(ws / "AGENTS.override.md", "# Hand-written override\n")
    write_agent(
        name="GeneralPurpose",
        modules=(),
        extra_front="keep_coding_instructions: true\n",
        body="Partner layer.\n",
    )
    report = run(agent="GeneralPurpose", skills=["@Library/ordinary"])
    assert any("AGENTS.override.md" in w for w in report["warnings"])
    assert (ws / "AGENTS.override.md").read_text(encoding="utf-8") == "# Hand-written override\n"
    assert not (ws / "AGENTS.override.md.bak").exists()

    # 3. Withdrawing `agent` restores pre-existing user `outputStyle`, `permissions.deny`, and Codex settings.
    report_out = run(agent=None, skills=["@Library/ordinary"])
    assert not report_out["warnings"]
    assert json.loads((ws / ".claude/settings.json").read_text(encoding="utf-8")) == pre_claude
    assert tomllib.loads((ws / ".codex/config.toml").read_text(encoding="utf-8")) == {
        "project_doc_fallback_filenames": ["TEAM.md"],
        "project_doc_max_bytes": 131072,
    }
    assert (ws / "AGENTS.override.md").read_text(encoding="utf-8") == "# Hand-written override\n"
    assert not (ws / ".duet").exists()


def test_nested_git_repo_projects_do_not_duplicate_or_leak_codex_additive_prompt(tmp_path):
    lib = tmp_path / "Library"
    bundle = lib / "instructions/core"
    put(lib / "INDEX.md", "---\nfolder-type: project\nname: Library\n---\n")
    put(lib / "context.json", '{"version": 4}\n')
    put(
        bundle / "agents/GeneralPurpose.md",
        "---\nname: GeneralPurpose\nkeep_coding_instructions: true\n---\nPartner body.\n",
    )
    put(
        bundle / "agents/Specialist.md",
        "---\nname: Specialist\nkeep_coding_instructions: false\n---\nSpecialist body.\n",
    )

    parent = tmp_path / "Roman"
    (parent / ".git").mkdir(parents=True)
    put(parent / "INDEX.md", "---\nfolder-type: project\nname: Roman\n---\n")
    put(parent / "context.json", '{"version": 4}\n')

    child_add = parent / "Anglosphere"
    put(child_add / "INDEX.md", "---\nfolder-type: project\nname: Anglosphere\n---\n")
    put(child_add / "context.json", '{"version": 4}\n')

    # Installed with a replacing agent, as a retired `"agent": "Specialist"` once did.
    child_full = parent / "TechEd"
    put(child_full / "INDEX.md", "---\nfolder-type: project\nname: TechEd\n---\n")
    put(child_full / "context.json", '{"version": 4}\n')

    homes = {
        "Library": str(lib),
        "Roman": str(parent),
        "Anglosphere": str(child_add),
        "TechEd": str(child_full),
    }
    specialist = find_agent("Specialist", homes)

    def install_specialist():
        return _install_project(child_full, read_manifest(child_full, []), None, homes, specialist)

    for folder in (parent, child_add):
        manifest = read_manifest(folder, [])
        assert manifest is not None
        deploy_instructions(folder, manifest, None, homes)
    install_specialist()

    parent_cfg = tomllib.loads((parent / ".codex/config.toml").read_text(encoding="utf-8"))
    child_add_cfg = tomllib.loads((child_add / ".codex/config.toml").read_text(encoding="utf-8"))
    child_full_cfg = tomllib.loads((child_full / ".codex/config.toml").read_text(encoding="utf-8"))

    assert parent_cfg["project_doc_fallback_filenames"] == [".duet-instructions.md"]
    child_fname = child_add_cfg["project_doc_fallback_filenames"][0]
    assert child_fname != ".duet-instructions.md"
    assert (child_add / child_fname).is_file()
    assert not (parent / child_fname).exists()
    # Full-replacement child overrides inherited fallback filenames with `[]`.
    assert child_full_cfg["model_instructions_file"] == "duet-instructions.md"
    assert child_full_cfg["project_doc_fallback_filenames"] == []

    # Repeat deploy on full-replacement child is strictly idempotent (no mtime churn on config.toml).
    cfg_file = child_full / ".codex/config.toml"
    mtime_before = cfg_file.stat().st_mtime_ns
    install_specialist()
    assert cfg_file.stat().st_mtime_ns == mtime_before

    # If the ancestor inside the same Git repo has a user AGENTS.md (causing Duet to generate
    # parent/AGENTS.override.md), child deploys emit an explicit warning.
    put(parent / "AGENTS.md", "Parent user instructions.\n")
    manifest_parent = read_manifest(parent, [])
    assert manifest_parent is not None
    deploy_instructions(parent, manifest_parent, None, homes)
    assert (parent / "AGENTS.override.md").is_file()
    child_report = install_specialist()
    assert any("AGENTS.override.md" in w for w in child_report["warnings"])


def test_nested_specialist_project_moves_to_its_own_general_purpose_doc(tmp_path):
    """A child project that a replacing agent left with `project_doc_fallback_filenames = []`
    gets GeneralPurpose under its own file name, and the `[]` is not taken for the user's."""
    lib = tmp_path / "Library"
    put(lib / "INDEX.md", "---\nfolder-type: project\nname: Library\n---\n")
    put(lib / "context.json", '{"version": 4}\n')
    put(lib / "instructions/core/agents/GeneralPurpose.md",
        "---\nname: GeneralPurpose\nkeep_coding_instructions: true\n---\nPartner body.\n")
    put(lib / "instructions/core/agents/Specialist.md", "---\nname: Specialist\n---\nSpecialist body.\n")
    parent = tmp_path / "Roman"
    (parent / ".git").mkdir(parents=True)
    child = parent / "TechEd"
    for folder, name in ((parent, "Roman"), (child, "TechEd")):
        put(folder / "INDEX.md", f"---\nfolder-type: project\nname: {name}\n---\n")
        put(folder / "context.json", '{"version": 4}\n')
    homes = {"Library": str(lib), "Roman": str(parent), "TechEd": str(child)}
    deploy_instructions(parent, read_manifest(parent, []), None, homes)
    _install_project(child, read_manifest(child, []), None, homes, find_agent("Specialist", homes))
    cfg_file = child / ".codex/config.toml"
    assert tomllib.loads(cfg_file.read_text(encoding="utf-8"))["project_doc_fallback_filenames"] == []

    report = deploy_instructions(child, read_manifest(child, []), None, homes)
    assert report["mode"] == "agent" and not report["errors"]
    cfg = tomllib.loads(cfg_file.read_text(encoding="utf-8"))
    own_doc = cfg["project_doc_fallback_filenames"][0]
    assert cfg == {"project_doc_fallback_filenames": [own_doc], "project_doc_max_bytes": 131072}
    assert own_doc != ".duet-instructions.md" and (child / own_doc).is_file()
    assert "Partner body." in (child / own_doc).read_text(encoding="utf-8")
    assert not (child / ".codex/duet-instructions.md").exists()
    state_file = child / ".duet/prompt-state.json"
    state = json.loads(state_file.read_text(encoding="utf-8")) if state_file.exists() else {}
    assert "user_fallback_filenames" not in state.get("codex", {})
    assert "\nduet-retired: " in (child / ".claude/agents/Specialist.md").read_text(encoding="utf-8")
    assert not (child / ".agents/agents/Specialist").exists()

    before = snapshot(child), (child / own_doc).stat().st_mtime_ns
    deploy_instructions(child, read_manifest(child, []), None, homes)
    assert (snapshot(child), (child / own_doc).stat().st_mtime_ns) == before


def test_prompt_state_survives_mid_install_and_withdrawal_failures(tmp_path):
    lib = tmp_path / "Library"
    put(lib / "INDEX.md", "---\nfolder-type: project\nname: Library\n---\n")
    put(lib / "context.json", '{"version": 4}\n')
    put(
        lib / "instructions/core/agents/GeneralPurpose.md",
        "---\nname: GeneralPurpose\nkeep_coding_instructions: true\n---\nPartner overlay.\n",
    )

    ws = tmp_path / "App"
    put(ws / "INDEX.md", "---\nfolder-type: project\nname: App\n---\n")
    put(ws / "context.json", '{"version": 4}\n')
    put(
        ws / ".claude/settings.json",
        '{\n  "outputStyle": "UserCustomStyle",\n  "permissions": {\n    "deny": [\n      "mcp__bb-bridge__update_environment_directory"\n    ]\n  }\n}\n',
    )
    put(
        ws / ".codex/config.toml",
        'project_doc_fallback_filenames = ["TEAM.md"]\nproject_doc_max_bytes = 65536\n',
    )
    homes = {"Library": str(lib), "App": str(ws)}

    # 1. Simulate Antigravity failure AFTER Claude & Codex were written: block `.agents` via symlink.
    outside = tmp_path / "outside-agy"
    outside.mkdir()
    (ws / ".agents").symlink_to(outside)

    m_agent = read_manifest(ws, [])
    assert m_agent is not None
    r_partial = deploy_instructions(ws, m_agent, None, homes)
    assert r_partial["errors"]  # symlink blocked Antigravity
    # `.duet/prompt-state.json` was persisted BEFORE Claude/Codex mutated!
    assert (ws / ".duet/prompt-state.json").is_file()

    # Repair Antigravity and re-deploy GeneralPurpose.
    (ws / ".agents").unlink()
    r_retry = deploy_instructions(ws, m_agent, None, homes)
    assert not r_retry["errors"]

    # 2. Break `.codex/config.toml` syntax, then withdraw the agent.
    put(ws / ".codex/config.toml", "broken = [unclosed\n")

    def withdraw():
        return _install_project(ws, m_agent, None, homes, None)

    r_broken_withdraw = withdraw()
    assert any("not valid TOML" in w for w in r_broken_withdraw["warnings"])
    # Claude was restored and popped, while Codex state stays safely in `prompt-state.json`!
    saved_mid = tomllib.loads(
        'x = 1\n'  # sanity dummy
    ) and __import__("json").loads((ws / ".duet/prompt-state.json").read_text(encoding="utf-8"))
    assert "claude" not in saved_mid
    assert saved_mid["codex"]["user_fallback_filenames"] == ["TEAM.md"]
    assert saved_mid["codex"]["user_max_bytes"] == 65536

    # 3. Corrupted `prompt-state.json` refuses to overwrite or delete state.
    raw_valid_state = (ws / ".duet/prompt-state.json").read_text(encoding="utf-8")
    (ws / ".duet/prompt-state.json").write_text("{corrupt", encoding="utf-8")
    with pytest.raises(AgentDeployError, match="prompt-state.json"):
        withdraw()
    with pytest.raises(AgentDeployError, match="prompt-state.json"):
        deploy_instructions(ws, m_agent, None, homes)
    (ws / ".duet/prompt-state.json").write_text(raw_valid_state, encoding="utf-8")

    # Repair `.codex/config.toml` to the Duet-deployed TOML and re-run withdrawal.
    put(
        ws / ".codex/config.toml",
        'project_doc_fallback_filenames = [".duet-instructions.md"]  # AUTO-GENERATED by Duet (system_prompt)\n'
        'project_doc_max_bytes = 131072  # AUTO-GENERATED by Duet (system_prompt)\n',
    )
    r_clean_withdraw = withdraw()
    assert not r_clean_withdraw["warnings"]
    assert not (ws / ".duet/prompt-state.json").exists()

    claude_after = __import__("json").loads((ws / ".claude/settings.json").read_text(encoding="utf-8"))
    assert claude_after["outputStyle"] == "UserCustomStyle"
    assert "mcp__bb-bridge__update_environment_directory" in claude_after["permissions"]["deny"]
    codex_after = tomllib.loads((ws / ".codex/config.toml").read_text(encoding="utf-8"))
    assert codex_after["project_doc_fallback_filenames"] == ["TEAM.md"]
    assert codex_after["project_doc_max_bytes"] == 65536


def test_calibration_file_and_visible_false_stay_out_of_the_prompt(agent_lab):
    ws, _, bundle, write_agent, run = agent_lab
    put(bundle / "agents/Role-calibration.md", "---\nkey: secret\n---\nCommon calibration reading.\n")
    write_agent(modules=(), extra_front="visible: false\n", body="Body\n{{{duet.catalog}}}\n")
    run()
    assert "visible:" not in (ws / ".claude/agents/Role.md").read_text(encoding="utf-8")


@pytest.mark.parametrize(("call", "shown"), [
    ("!памятка", "`!памятка`, `!help`"),
    ("!HELP", "`!HELP`, `!памятка`"),
    ("`!card`, `!help`", "`!card`, `!help`, `!памятка`"),
    ("!help, !памятка", "`!help`, `!памятка`"),
])
def test_an_agent_that_declares_one_name_of_the_help_command_owns_both(agent_lab, call, shown):
    """`!help` and `!памятка` are one command to the person, so they never give different answers."""
    ws, _, _, write_agent, run = agent_lab
    write_agent(
        modules=(),
        extra_front=f'commands:\n  - call: "{call}"\n    summary: "Domain memo."\n    procedure: "@Library/Memo.md"\n',
        body="Body\n{{{duet.catalog}}}\n",
    )
    run()
    text = (ws / ".claude/agents/Role.md").read_text(encoding="utf-8")
    rows = [line for line in text.splitlines() if line.startswith("| `!")]
    assert rows == [f"| {shown} | Domain memo. | @Library/Memo.md |"]


def test_the_two_names_of_the_help_command_cannot_have_two_owners(agent_lab):
    _, _, bundle, write_agent, run = agent_lab
    put(
        bundle / "modules/b/main.md",
        '---\nread_when: use b\ncommands:\n  - call: "!help"\n    summary: "Module memo."\n---\nb body\n',
    )
    write_agent(
        modules=('"@Library/instructions/core/modules/b"',),
        extra_front='commands:\n  - call: "!памятка"\n    summary: "Domain memo."\n',
        body="Body\n{{{duet.catalog}}}\n",
    )
    with pytest.raises(AgentDeployError, match="duplicate command"):
        run()


def test_the_partials_of_a_prompt_named_in_nfd_are_its_dependencies(agent_lab):
    """A prompt found by listing its folder is read from there, though its address is in NFC."""
    ws, home, bundle, write_agent, _ = agent_lab
    name = unicodedata.normalize("NFD", "한글")
    (bundle / "agents/Role.md").unlink()
    write_agent(name=name)
    spec = find_agent(name, lab_homes(ws, home))
    assert "@Library/instructions/core/parts/TXT-nested.md" in collect_agent_dependencies(spec, None, lab_homes(ws, home))
