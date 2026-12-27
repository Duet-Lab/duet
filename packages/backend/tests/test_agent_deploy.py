"""Bundle & agent-mode deployment: compile first, then install across Claude Code, Codex, Antigravity, and `.duet/modules/`."""

import json
import os
import stat
import tomllib

import pytest

from services.agent_templates import AgentDeployError, AgentInstallError
from services.deploy_instructions import CLAUDE_DISALLOWED_TOOL, GENERATED_BANNER, deploy_instructions
from services.manifest import read_manifest


def put(file, content):
    file.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        file.write_bytes(content)
    else:
        file.write_text(content, encoding="utf-8")
    return file


@pytest.fixture
def agent_lab(tmp_path):
    ws, home = tmp_path / "workspace", tmp_path / "sources"
    homes = {"Role": str(ws), "role": str(ws), "Library": str(home)}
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
            f"---\nread_when: use {name} & review{req}{cmd}\n---\n{{{{> @Library/instructions/core/modules/{name}/parts/TXT-example.md}}}}\n",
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
        data = {"version": 4}
        if not overrides:
            data.update(agent="Role", skills=["@Library/ordinary"])
        else:
            data.update(overrides)
        put(ws / "context.json", json.dumps(data))
        errors = []
        manifest = read_manifest(ws, errors)
        if not manifest:
            raise AgentDeployError("context.json", errors[0]["description"])
        return deploy_instructions(ws, manifest, None, homes)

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
    report = run()
    assert report["mode"] == "agent" and not report["warnings"] and not report["errors"]

    # Modules install into `.duet/modules/<name>/` with compiled `SKILL.md` and preserved subfolders.
    mod_a = ws / ".duet/modules/a"
    mod_b = ws / ".duet/modules/b"
    assert "@Library/instructions/core/modules/a/main.md" in (mod_a / "SKILL.md").read_text(encoding="utf-8")
    assert "a body" in (mod_a / "SKILL.md").read_text(encoding="utf-8")
    assert "read_when:" not in (mod_a / "SKILL.md").read_text(encoding="utf-8")
    assert (mod_a / "references/group/data.bin").read_bytes() == bytes(range(256))
    assert (mod_a / "assets/template.txt").read_text(encoding="utf-8") == "asset {{kept_raw}}\n"
    script = mod_a / "scripts/check"
    assert script.read_bytes() == b"raw {{not_a_template}}"
    assert os.name == "nt" or script.stat().st_mode & stat.S_IXUSR
    assert (mod_b / "scripts/empty").is_dir()
    assert not (mod_a / "parts").exists() and not (mod_a / "tests").exists() and not (mod_a / "spec").exists()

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
        assert "`.duet/modules/a/SKILL.md` | use a & review" in text
        assert "`!help`, `!памятка`" in text and "`!alpha`" in text

    assert json.loads((ws / ".claude/settings.json").read_text(encoding="utf-8")) == {"agent": "Role"}
    assert '"duet-instructions.md"' in (ws / ".codex/config.toml").read_text(encoding="utf-8")

    before = snapshot(ws)
    run()
    assert before == snapshot(ws)

    # Removing module `a` and standalone `ordinary` prunes both into their respective `.pruned/` backups.
    write_agent(modules=('"@Library/instructions/core/modules/b"',))
    run(agent="Role", skills=[])
    assert not (ws / ".duet/modules/a").exists()
    assert (ws / ".duet/modules/.pruned/a/SKILL.md").is_file()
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
    ws, _, bundle, write_agent, run = agent_lab
    # Pre-existing user AGENTS.md in the project root (e.g. `@ДомоДел/AGENTS.md`).
    put(ws / "AGENTS.md", "# Existing Project Rules\nKeep user rules intact.\n")
    write_agent(
        name="GeneralPurpose",
        modules=('"@Library/instructions/core/modules/b"',),
        extra_front="keep_coding_instructions: true\n",
        body="Additive Duet layer.\n\n{{{duet.catalog}}}\n",
    )

    report = run(agent="GeneralPurpose")
    assert report["mode"] == "agent" and not report["warnings"] and not report["errors"]

    # 1. Claude Code: `.claude/output-styles/GeneralPurpose.md` + `outputStyle` in settings.json.
    style_text = (ws / ".claude/output-styles/GeneralPurpose.md").read_text(encoding="utf-8")
    assert "keep-coding-instructions: true" in style_text
    assert "Additive Duet layer." in style_text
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
    run(agent="GeneralPurpose")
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
    ws, home, _, write_agent, run = agent_lab
    # Module `a` declares `requires: ["@Library/instructions/core/modules/b"]`; omitting `b` transitively includes it.
    write_agent(modules=('"@Library/instructions/core/modules/a"',))
    report = run()
    assert report["mode"] == "agent"
    assert (ws / ".duet/modules/a/SKILL.md").is_file()
    assert (ws / ".duet/modules/b/SKILL.md").is_file()

    # Substituting a same-named module `b` from a different bundle conflicts with `a`'s exact `requires` ref.
    put(home / "instructions/other/modules/b/main.md", "---\nread_when: wrong b\n---\nWrong b\n")
    write_agent(
        modules=(
            '"@Library/instructions/other/modules/b"',
            '"@Library/instructions/core/modules/a"',
        )
    )
    with pytest.raises(AgentDeployError, match="conflicts with @Library/instructions/other/modules/b"):
        run()


@pytest.mark.parametrize("old", [
    {"workspace_type": "agent"},
    {"system_prompt": "@Library/style.md"},
    {"default_agent": "Role"},
    {"agent": {"name": "Role", "workspace": "@Role"}},
])
def test_retired_manifest_keys_are_rejected(agent_lab, old):
    ws, _, _, _, run = agent_lab
    with pytest.raises(AgentDeployError):
        run(**old)
    assert not snapshot(ws)


def test_switch_modes_and_prune_old_set(agent_lab):
    ws, _, _, _, run = agent_lab
    run(skills=["@Library/ordinary"])
    run()
    run(skills=["@Library/ordinary"])
    assert (ws / ".duet/modules/.pruned/a/SKILL.md").is_file()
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
    ("modules/b/main.md", "---\nread_when: x\n---\n{{agent.name}}", "agent"),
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
    run()
    assert (ws / ".duet/modules/a/references/tests/sample").read_text(encoding="utf-8") == "example"
    assert not (ws / ".duet/modules/a/scripts/__pycache__").exists()
    assert not (ws / ".duet/modules/b/references/.pytest_cache").exists()


def test_two_module_paths_with_same_basename_fail_before_install(agent_lab):
    ws, home, _, write_agent, run = agent_lab
    put(home / "instructions/other/modules/A/main.md", "---\nread_when: checking\n---\nModule")
    write_agent(
        modules=(
            '"@Library/instructions/core/modules/a"',
            '"@Library/instructions/core/modules/b"',
            '"@Library/instructions/other/modules/A"',
        )
    )
    with pytest.raises(AgentDeployError, match="conflicts with @Library/instructions/core/modules/a"):
        run()
    assert not snapshot(ws)


def test_module_dir_and_duet_provider_template_variables(agent_lab):
    ws, _, bundle, write_agent, run = agent_lab
    put(
        bundle / "modules/b/main.md",
        "---\nread_when: run helper\n---\nRun `{{{duet.module_dir}}}/scripts/run.py` under `{{{duet.modules_root}}}`.\n",
    )
    write_agent(
        modules=('"@Library/instructions/core/modules/b"',),
        body="Body {{#duet.provider.codex}}CODEX_ONLY{{/duet.provider.codex}}\n{{{duet.catalog}}}\n",
    )
    run()
    assert "`.duet/modules/b/scripts/run.py` under `.duet/modules`" in (
        ws / ".duet/modules/b/SKILL.md"
    ).read_text(encoding="utf-8")
    assert "CODEX_ONLY" in (ws / ".codex/duet-instructions.md").read_text(encoding="utf-8")
    assert "CODEX_ONLY" not in (ws / ".claude/agents/Role.md").read_text(encoding="utf-8")

    # Deploying the same module as a standalone skill switches `duet.module_dir` to `.agents/skills/b`.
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
    put(parent / "context.json", '{"version": 4, "agent": "GeneralPurpose"}\n')

    child_add = parent / "Anglosphere"
    put(child_add / "INDEX.md", "---\nfolder-type: project\nname: Anglosphere\n---\n")
    put(child_add / "context.json", '{"version": 4, "agent": "GeneralPurpose"}\n')

    child_full = parent / "TechEd"
    put(child_full / "INDEX.md", "---\nfolder-type: project\nname: TechEd\n---\n")
    put(child_full / "context.json", '{"version": 4, "agent": "Specialist"}\n')

    homes = {
        "Library": str(lib),
        "Roman": str(parent),
        "Anglosphere": str(child_add),
        "TechEd": str(child_full),
    }
    for folder in (parent, child_add, child_full):
        manifest = read_manifest(folder, [])
        assert manifest is not None
        deploy_instructions(folder, manifest, None, homes)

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
    manifest_full = read_manifest(child_full, [])
    assert manifest_full is not None
    deploy_instructions(child_full, manifest_full, None, homes)
    assert cfg_file.stat().st_mtime_ns == mtime_before

    # If the ancestor inside the same Git repo has a user AGENTS.md (causing Duet to generate
    # parent/AGENTS.override.md), child deploys emit an explicit warning.
    put(parent / "AGENTS.md", "Parent user instructions.\n")
    manifest_parent = read_manifest(parent, [])
    assert manifest_parent is not None
    deploy_instructions(parent, manifest_parent, None, homes)
    assert (parent / "AGENTS.override.md").is_file()
    child_report = deploy_instructions(child_full, manifest_full, None, homes)
    assert any("AGENTS.override.md" in w for w in child_report["warnings"])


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
    put(ws / "context.json", '{"version": 4, "agent": "GeneralPurpose"}\n')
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

    # 2. Break `.codex/config.toml` syntax, then withdraw `agent` from `context.json`.
    put(ws / ".codex/config.toml", "broken = [unclosed\n")
    put(ws / "context.json", '{"version": 4}\n')
    m_empty = read_manifest(ws, [])
    assert m_empty is not None
    r_broken_withdraw = deploy_instructions(ws, m_empty, None, homes)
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
        deploy_instructions(ws, m_empty, None, homes)
    (ws / ".duet/prompt-state.json").write_text(raw_valid_state, encoding="utf-8")

    # Repair `.codex/config.toml` to the Duet-deployed TOML and re-run withdrawal.
    put(
        ws / ".codex/config.toml",
        'project_doc_fallback_filenames = [".duet-instructions.md"]  # AUTO-GENERATED by Duet (system_prompt)\n'
        'project_doc_max_bytes = 131072  # AUTO-GENERATED by Duet (system_prompt)\n',
    )
    r_clean_withdraw = deploy_instructions(ws, m_empty, None, homes)
    assert not r_clean_withdraw["warnings"]
    assert not (ws / ".duet/prompt-state.json").exists()

    claude_after = __import__("json").loads((ws / ".claude/settings.json").read_text(encoding="utf-8"))
    assert claude_after["outputStyle"] == "UserCustomStyle"
    assert "mcp__bb-bridge__update_environment_directory" in claude_after["permissions"]["deny"]
    codex_after = tomllib.loads((ws / ".codex/config.toml").read_text(encoding="utf-8"))
    assert codex_after["project_doc_fallback_filenames"] == ["TEAM.md"]
    assert codex_after["project_doc_max_bytes"] == 65536


def test_calibration_file_visible_false_and_command_disambiguation(agent_lab):
    ws, _, bundle, write_agent, run = agent_lab
    put(bundle / "agents/Role-calibration.md", "---\nkey: secret\n---\nCommon calibration reading.\n")
    write_agent(
        modules=(),
        extra_front='visible: false\ncommands:\n  - call: "!памятка"\n    summary: "Domain memo."\n    procedure: "@Library/Memo.md"\n',
        body="Body\n{{{duet.catalog}}}\n",
    )
    run()
    claude_text = (ws / ".claude/agents/Role.md").read_text(encoding="utf-8")
    assert "visible:" not in claude_text
    # `!памятка` is claimed by the domain command, so built-in help keeps only `!help`.
    assert "| `!help` | Explain what chat commands you have. | — |" in claude_text
    assert "| `!памятка` | Domain memo. | @Library/Memo.md |" in claude_text
