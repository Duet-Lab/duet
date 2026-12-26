"""Agent-mode deployment: compile first, then use the existing client installers."""

import json
import os
import stat

import pytest

from services.agent_templates import AgentDeployError, AgentInstallError
from services.deploy_instructions import CLAUDE_DISALLOWED_TOOL, deploy_instructions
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
    put(ws / "INDEX.md", "---\nname: Role\n---\n")
    agent = {
        "name": "Role", "display": "Сократ", "workspace": "@Role", "sysprompt": "@Library/style.md",
        "boot-skill": {"path": "@Library/onboarding.md", "modules": ["@Library/a", "@Library/b"]},
        "skills": ["@Library/ordinary"], "settings": {"enabled": False}, "empty": [],
    }
    put(home / "style.md", "---\nname: Role\n---\n{{agent.display}}\n{{> head.md}}\n")
    put(home / "head.md", "---\nunused: metadata\n---\n{{> @Library/nested.md}}\n---\nafter\n")
    put(home / "nested.md", "{{agent.workspace}}\n")
    put(home / "onboarding.md", "---\nname: onboarding\ndescription: Start here\n---\n{{> catalog.md}}\n")
    put(home / "catalog.md", "{{#boot_modules}}\n{{{path}}} | {{{read_when}}}\n{{/boot_modules}}\n")
    for name in ("a", "b"):
        put(home / name / "main.md", f"---\nread_when: use {name} & review\n---\n{{{{> parts/example.md}}}}\n")
        put(home / name / "parts/example.md", name + " {{agent.display}}\n")
        put(home / name / "tests/test.py", "not installed")
        put(home / name / "spec/spec.md", "not installed")
    put(home / "a/references/group/data.bin", bytes(range(256)))
    put(home / "a/scripts/check", b"raw {{not_a_template}}").chmod(0o755)
    (home / "b/scripts/empty").mkdir(parents=True)
    put(home / "ordinary/SKILL.md", "# Unrendered {{as_written}}\n")
    put(home / "ordinary/tests/test.py", "excluded")

    def run(**overrides):
        data = {"version": 4, **overrides}
        if "skills" not in overrides and "system_prompt" not in overrides:
            data.update(workspace_type="agent", agent=agent)
        put(ws / "context.json", json.dumps(data))
        errors = []
        manifest = read_manifest(ws, errors)
        if not manifest:
            raise AgentDeployError("context.json", errors[0]["description"])
        return deploy_instructions(ws, manifest, None, homes)
    return ws, home, agent, run


def snapshot(ws):
    return {str(p.relative_to(ws)): (stat.S_IMODE(p.stat().st_mode), p.stat().st_mtime_ns,
                                    p.read_bytes() if p.is_file() else None)
            for root in (".claude", ".codex", ".agents")
            for p in [ws / root, *(ws / root).rglob("*")] if p.exists()}


def test_complete_build_and_idempotent_reinstall(agent_lab):
    ws, _, agent, run = agent_lab
    report = run()
    assert report["mode"] == "agent" and not report["warnings"] and not report["errors"]
    for base in (".claude", ".agents"):
        root = ws / base / "skills/onboarding"
        text = (root / "SKILL.md").read_text(encoding="utf-8")
        assert text.index("references/a.md | use a & review") < text.index("references/b.md | use b & review")
        assert "@Library/onboarding.md" in text
        for name in ("a", "b"):
            main = (root / f"references/{name}.md").read_text(encoding="utf-8")
            assert f"@Library/{name}/main.md" in main and f"{name} Сократ" in main and "read_when:" not in main
        assert (root / "references/a/group/data.bin").read_bytes() == bytes(range(256))
        script = root / "scripts/a/check"
        assert script.read_bytes() == b"raw {{not_a_template}}"
        assert os.name == "nt" or script.stat().st_mode & stat.S_IXUSR  # Windows has no x-bit
        assert not (root / "scripts/b").exists() and not (root / "references/b").exists()
        assert not (root / "parts").exists() and not (root / "tests").exists()
        assert "{{as_written}}" in (root.parent / "ordinary/SKILL.md").read_text(encoding="utf-8")
        assert not (root.parent / "ordinary/tests").exists()
    for rel in (".claude/agents/Role.md", ".codex/duet-instructions.md", ".agents/agents/Role/agent.md"):
        text = (ws / rel).read_text(encoding="utf-8")
        assert "Сократ" in text and "@Library/style.md" in text
        assert "@Role\n---\nafter" in text and "unused: metadata" not in text
    assert json.loads((ws / ".claude/settings.json").read_text(encoding="utf-8")) == {"agent": "Role"}
    assert '"duet-instructions.md"' in (ws / ".codex/config.toml").read_text(encoding="utf-8")
    before = snapshot(ws)
    run()
    assert before == snapshot(ws)
    agent["boot-skill"]["modules"].pop()
    del agent["skills"]
    run()
    assert not (ws / ".claude/skills/onboarding/references/b.md").exists()
    assert (ws / ".claude/skills/.pruned/ordinary/SKILL.md").is_file()


@pytest.mark.parametrize("old", [{"skills": []}, {"skills": None}, {"system_prompt": None}])
def test_legacy_keys_do_not_mask_invalid_agent(agent_lab, old):
    ws, _, _, run = agent_lab
    for invalid in (None, 42):
        with pytest.raises(AgentDeployError, match="ordinary workspaces"):
            run(agent=invalid, **old)
    assert not (ws / ".claude/skills/onboarding").exists()


def test_switch_modes_and_prune_old_set(agent_lab):
    ws, _, _, run = agent_lab
    run(skills=["@Library/ordinary"])
    run()
    run(skills=["@Library/ordinary"])
    assert (ws / ".claude/skills/.pruned/onboarding/SKILL.md").is_file()
    assert not (ws / ".claude/settings.json").exists()
    assert "\nduet-retired: " in (ws / ".claude/agents/Role.md").read_text(encoding="utf-8")


def test_switch_modes_with_a_new_prompt_name_retires_the_old_agent(agent_lab):
    ws, home, _, run = agent_lab
    run()
    put(home / "other.md", "Other prompt")
    report = run(system_prompt="@Library/other.md")
    assert report["mode"] == "legacy"
    assert json.loads((ws / ".claude/settings.json").read_text(encoding="utf-8")) == {"agent": "other"}
    assert "\nduet-retired: " in (ws / ".claude/agents/Role.md").read_text(encoding="utf-8")
    run()
    assert json.loads((ws / ".claude/settings.json").read_text(encoding="utf-8")) == {"agent": "Role"}
    assert "duet-retired" not in (ws / ".claude/agents/Role.md").read_text(encoding="utf-8")


def test_mcp_servers_in_agent_mode(agent_lab):
    ws, home, _, run = agent_lab
    servers = {"stardew": {"url": "http://localhost:24842"}, "bad": {"command": "npx"}}
    report = run(mcp_servers=servers)
    assert report["mode"] == "agent"
    assert report["warnings"] == ["mcp_servers: bad: unknown fields: command; skipped"]
    assert report["deployed"]["mcp_servers_deployed"] == ["stardew"]
    claude = {"mcpServers": {"stardew": {"type": "http", "url": "http://localhost:24842"}}}
    assert json.loads((ws / ".mcp.json").read_text(encoding="utf-8")) == claude
    assert "[mcp_servers.stardew]" in (ws / ".codex/config.toml").read_text(encoding="utf-8")

    # A failed build changes nothing, `.mcp.json` included.
    put(home / "head.md", "{{oops}}")
    before = snapshot(ws)
    with pytest.raises(AgentDeployError):
        run(mcp_servers={})
    assert snapshot(ws) == before
    assert json.loads((ws / ".mcp.json").read_text(encoding="utf-8")) == claude


def test_unsafe_config_toml_stops_the_agent_install(agent_lab):
    ws, _, _, run = agent_lab
    put(ws / ".codex/config.toml", "mcp_servers = { a = { url = 'http://a' } }\n")
    with pytest.raises(AgentInstallError, match="config.toml"):
        run(mcp_servers={})


def test_agent_mode_keeps_the_authors_fields_as_written(agent_lab):
    ws, home, _, run = agent_lab
    fields = 'initialPrompt: "1e3"\nplain: yes\ntools:\n  - "0o17"\ntext: |\n  last\n'
    put(home / "style.md", f"---\nname: Role\n{fields}---\nPrompt\n")
    run()
    text = (ws / ".claude/agents/Role.md").read_text(encoding="utf-8")
    assert text.startswith(
        f'---\nname: "Role"\ndescription: "Role"\n'
        f"disallowedTools: {CLAUDE_DISALLOWED_TOOL}\n{fields}---\n<!-- "
    )

    put(home / "style.md", "---\n{name: Role, model: opus}\n---\nPrompt\n")
    with pytest.raises(AgentDeployError, match="frontmatter layout"):
        run()
    assert (ws / ".claude/agents/Role.md").read_text(encoding="utf-8") == text


def test_agent_install_replaces_a_selected_symlinked_agent_of_the_user(agent_lab, tmp_path):
    ws, _, _, run = agent_lab
    mine = put(tmp_path / "shared/Mine.md", "---\nname: Mine\ndescription: d\n---\nMine")
    put(ws / ".claude/settings.json", '{"agent": "Mine"}')
    (ws / ".claude/agents").mkdir()
    (ws / ".claude/agents/Mine.md").symlink_to(mine)
    run()
    assert json.loads((ws / ".claude/settings.json").read_text(encoding="utf-8")) == {"agent": "Role"}
    assert (ws / ".claude/agents/Mine.md").is_symlink() and mine.read_text(encoding="utf-8").endswith("Mine")
    assert (ws / ".codex/duet-instructions.md").is_file()


def test_fence_inside_the_frontmatter_fails_before_install(agent_lab):
    ws, home, _, run = agent_lab
    put(home / "style.md", "---\nname: Role\ndescription: a---b\n---\nPrompt")
    with pytest.raises(AgentDeployError, match="---"):
        run(mcp_servers={"stardew": {"url": "http://localhost:24842"}})
    assert not snapshot(ws) and not (ws / ".mcp.json").exists()


@pytest.mark.parametrize(("source", "bad", "reason"), [
    ("b/main.md", "# no metadata", "read_when"),
    ("b/main.md", "---\nread_when: 123\n---\nHi", "read_when"),
    ("b/main.md", "---\nread_when: ' '\n---\nHi", "read_when"),
    ("b/main.md", "---\nread_when: [\n---\nHi", "frontmatter"),
    ("b/main.md", "---\nread_when: x\n---\n", "empty module"),
    ("onboarding.md", "---\nname: other\ndescription: x\n---\nHi", "onboarding"),
    ("style.md", "{{#agent.missing}}x{{/agent.missing}}", "agent.missing"),
    ("style.md", "{{agent.name.upper}}", "agent.name.upper"),
    ("style.md", "{{#agent.settings.enabled}}{{> missing.md}}{{/agent.settings.enabled}}", "missing.md"),
    ("style.md", "{{> @Library/style.md}}", "partial cycle"),
    ("style.md", "{{> ../disallowed.md}}", "dot_segment"),
    ("style.md", "{{> /absolute.md}}", "relative partial"),
    ("style.md", "{{#oops}}", "Mustache"),
    ("head.md", "{{oops}}", "undefined"),
])
def test_bad_last_input_preserves_entire_previous_deploy(agent_lab, source, bad, reason):
    ws, home, _, run = agent_lab
    run()
    before = snapshot(ws)
    put(home / source, bad)
    with pytest.raises(AgentDeployError, match=reason):
        run()
    assert snapshot(ws) == before


def test_scoped_strict_json_lookup(agent_lab):
    ws, home, agent, run = agent_lab
    agent.update({"rows": [{"agent": {}}, {"name": "row2"}], "display": 'R&D', "zero": 0,
                  "nil": None, "dict": {}})
    put(home / "style.md", "---\nname: Role\n---\n{{#agent.rows}}[{{agent.display}}]{{/agent.rows}}/"
        "{{#agent.empty}}{{bogus}}{{/agent.empty}}{{^agent.dict}}empty{{/agent.dict}}/"
        "{{agent.zero}}/{{agent.nil}}/{{agent.rows.1.name}}/{{{agent.display}}}")
    run()
    assert "[R&amp;D][R&amp;D]/empty/0//row2/R&D" in (ws / ".claude/agents/Role.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("field,value", [("boot-skill", None), ("workspace", "@Nobody"), ("skills", 1)])
def test_invalid_declarations(agent_lab, field, value):
    ws, _, agent, run = agent_lab
    agent[field] = value
    with pytest.raises(AgentDeployError):
        run()
    assert not snapshot(ws)


def test_collisions_in_managed_skill_names(agent_lab):
    ws, home, agent, run = agent_lab
    put(home / "other/Onboarding/SKILL.md", "collision")
    agent["skills"] = ["@Library/other/Onboarding"]
    with pytest.raises(AgentDeployError, match="conflicts"):
        run()
    assert not snapshot(ws)


def test_asset_symlink_never_copied(agent_lab, tmp_path):
    ws, home, _, run = agent_lab
    (home / "a/scripts/external").symlink_to(put(tmp_path / "outside", b"outside"))
    with pytest.raises(AgentDeployError, match="external"):
        run()
    assert not snapshot(ws)


def test_case_only_rename_keeps_every_live_client_entry(agent_lab):
    ws, home, _, run = agent_lab
    run()
    put(home / "style.md", "---\nname: role\n---\nNew prompt")
    before = snapshot(ws)
    with pytest.raises(AgentDeployError, match="expected prompt name"):
        run()
    assert snapshot(ws) == before
    put(ws / "INDEX.md", "---\nname: role\n---\n")
    agent_lab[2].update(name="role", workspace="@role")
    run()
    for rel in (".claude/agents/role.md", ".agents/agents/role/agent.md"):
        assert "New prompt" in (ws / rel).read_text(encoding="utf-8")


def test_module_assets_can_include_test_examples_but_not_module_test_suite(agent_lab):
    ws, home, _, run = agent_lab
    put(home / "a/scripts/__pycache__/cached.pyc", b"ignored")
    put(home / "b/references/.pytest_cache/cache", "ignored")
    put(home / "a/references/tests/sample", "example")
    run()
    root = ws / ".agents/skills/onboarding"
    assert (root / "references/a/tests/sample").read_text(encoding="utf-8") == "example"
    assert not (root / "scripts/a/__pycache__").exists()
    assert not (root / "references/b").exists()


def test_two_module_paths_with_same_basename_fail_before_install(agent_lab):
    ws, home, agent, run = agent_lab
    put(home / "elsewhere/A/main.md", "---\nread_when: checking\n---\nModule")
    agent["boot-skill"]["modules"].append("@Library/elsewhere/A")
    with pytest.raises(AgentDeployError, match="conflicts with @Library/a"):
        run()
    assert not snapshot(ws)
