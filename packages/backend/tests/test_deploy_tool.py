"""Tests for `deploy_instructions(target)`, `GET /agents`, bundle deploy, and BB Workspace Tabs."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from pathlib import Path

import pytest
from httpx import AsyncClient

from mcp_handler import init_services, mcp
from scanner import Scanner
from services import orientation
from services.entities import EntitiesService
from services.orientation import OrientationService
from tests.fixtures import ManifestBuilder


def _skill(folder: Path, name: str, body: str | None = None) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(body or f"# {name}", encoding="utf-8")


@pytest.fixture
def lab(db, duet_data_builder, monkeypatch) -> dict:
    """Meta root project `Root` + sibling projects `Proj` (PRJ) and `Other` (OTH) under `BizRoot`."""
    builder = duet_data_builder
    builder.add_root_workspace("Root", meta=True)
    builder.add_root_workspace("BizRoot")
    builder.add_repo("Duet")
    builder.build(monkeypatch)

    root = builder.get_root_workspace_path(0)
    biz = builder.get_root_workspace_path(1)
    _skill(root / "_src" / "rootskill", "rootskill")
    _skill(root / "_src" / "sharedskill", "sharedskill", "# root-version")
    ManifestBuilder.workspace(root, "Root", meta=True, skills=["@Root/_src/rootskill", "@Root/_src/sharedskill"])

    proj = biz / "Proj"
    _skill(proj / "_src" / "projskill", "projskill")
    _skill(proj / "_src" / "sharedskill", "sharedskill", "# proj-override")
    ManifestBuilder.workspace(proj, "Proj", ticket_code="PRJ", skills=["@Proj/_src/projskill", "@Proj/_src/sharedskill"])
    t1 = proj / "work" / "PRJ001_Thing"
    t1.mkdir(parents=True)
    (t1 / "INDEX.md").write_text("---\nfolder-type: ticket\nticket-type: task\n---\n# PRJ001\n", encoding="utf-8")

    other = biz / "Other"
    ManifestBuilder.workspace(other, "Other", ticket_code="OTH")
    t2 = other / "work" / "OTH001_Other"
    t2.mkdir(parents=True)
    (t2 / "INDEX.md").write_text("---\nfolder-type: ticket\nticket-type: task\n---\n# OTH001\n", encoding="utf-8")

    Scanner(db, repos_path=builder.get_repos_path()).scan()
    service = OrientationService(db)
    init_services(service, EntitiesService(db), time.time())
    return {"root": root, "biz": biz, "proj": proj, "other": other, "service": service}


def _deployed_skills(report: dict) -> list[str]:
    assert report["status"] == "ok", report
    return report["deployed"]["skills_deployed"]


class TestAlphaPaths:
    def test_alpha_path_of_the_project_folder_deploys_it(self, lab: dict) -> None:
        report = lab["service"].deploy_instructions("@Proj")
        assert _deployed_skills(report) == ["projskill", "sharedskill"]
        assert (lab["proj"] / ".claude" / "skills" / "projskill" / "SKILL.md").is_file()

    @pytest.mark.parametrize("path", [
        "@Proj/_src/projskill", "@Proj/missing/file.md", "@PRJ001", "@PRJ001/notes.md",
    ])
    def test_folder_inside_a_project_deploys_nothing(self, lab: dict, path: str) -> None:
        report = lab["service"].deploy_instructions(path)
        assert report == {"status": "unknown", "reason": "not_a_project_folder"}
        assert not (lab["proj"] / ".claude").exists()

    @pytest.mark.parametrize("inside", ["work/PRJ001_Thing", "Area", "Area/deeper"])
    def test_absolute_folder_inside_a_project_deploys_nothing(self, lab: dict, inside: str) -> None:
        folder = lab["proj"] / inside
        folder.mkdir(parents=True, exist_ok=True)
        report = lab["service"].deploy_instructions(str(folder))
        assert report == {"status": "unknown", "reason": "not_a_project_folder"}
        assert not (lab["proj"] / ".claude").exists()

    def test_absolute_path_still_works(self, lab: dict) -> None:
        report = lab["service"].deploy_instructions(str(lab["proj"]))
        assert _deployed_skills(report) == ["projskill", "sharedskill"]

    @pytest.mark.parametrize("path", ["@Missing", "@Duet.git", "@PRJ999", "@Proj/../x"])
    def test_path_without_project(self, lab: dict, path: str) -> None:
        report = lab["service"].deploy_instructions(path)
        assert report == {"status": "unknown", "reason": "not_a_project_folder"}


@pytest.mark.asyncio
class TestEntries:
    async def test_http_accepts_target_and_legacy_workspace_path(self, lab: dict, client: AsyncClient) -> None:
        init_services(lab["service"], EntitiesService(lab["service"].db), time.time())
        for key in ("target", "project_path", "workspace_path"):
            response = await client.post("/deploy-instructions", json={key: "@Proj"})
            assert response.status_code == 200
            assert _deployed_skills(response.json()) == ["projskill", "sharedskill"]

    async def test_tool_returns_the_http_report(self, lab: dict, client: AsyncClient) -> None:
        init_services(lab["service"], EntitiesService(lab["service"].db), time.time())
        http = (await client.post("/deploy-instructions", json={"target": "@Proj"})).json()
        result = await mcp.call_tool("deploy_instructions", {"target": "@Proj"})
        content = result[0] if isinstance(result, tuple) else result
        assert json.loads(content[0].text) == http

    async def test_bad_change_file_is_an_error_in_both(self, lab: dict, client: AsyncClient) -> None:
        init_services(lab["service"], EntitiesService(lab["service"].db), time.time())
        bad = lab["proj"] / "instructions/changeset/2026/11/30/1738_Bad.md"
        bad.parent.mkdir(parents=True)
        bad.write_text("---\ntimezone: America/Vancouver\n---\n", encoding="utf-8")
        text = "Error: @Proj/instructions/changeset/2026/11/30/1738_Bad.md: 'affects' must be"

        response = await client.post("/deploy-instructions", json={"target": "@Proj"})
        assert response.status_code == 422
        assert response.json()["error"].startswith(text)

        result = await mcp.call_tool("deploy_instructions", {"target": "@Proj"})
        assert result.isError
        assert result.content[0].text.startswith(text)
        assert not (lab["proj"] / ".claude").exists()

    async def test_deploys_take_turns_and_the_server_keeps_answering(
        self, lab: dict, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        service = lab["service"]
        init_services(service, EntitiesService(service.db), time.time())
        guard, running, peaks = threading.Lock(), {}, {}
        started, release = threading.Event(), threading.Event()

        def slow_deploy(folder: Path) -> dict:
            with guard:
                running[folder] = running.get(folder, 0) + 1
                peaks[folder] = max(peaks.get(folder, 0), running[folder])
            started.set()
            assert release.wait(10)
            with guard:
                running[folder] -= 1
            return {"mode": "project", "notes": [], "deployed": {}, "warnings": [], "errors": []}

        monkeypatch.setattr(service, "_deploy_project_folder", slow_deploy)
        deploys = asyncio.gather(
            mcp.call_tool("deploy_instructions", {"target": "@Proj"}),
            client.post("/deploy-instructions", json={"target": "@Proj"}),
        )
        assert await asyncio.to_thread(started.wait, 10)
        assert (await asyncio.wait_for(client.get("/health"), 5)).status_code == 200
        release.set()
        await deploys
        assert peaks == {lab["proj"]: 1}


@pytest.mark.asyncio
async def test_agents_endpoint_and_bundle_deploy(lab, client):
    from tests.test_agent_deploy import put

    init_services(lab["service"], EntitiesService(lab["service"].db), time.time())
    put(
        lab["root"] / "instructions/core/agents/GlobalBot.md",
        '---\nname: GlobalBot\nicon: 🌍\ndescription: Global\nmodules:\n  - "@Root/instructions/core/modules/m"\n---\nGlobal prompt.\n',
    )
    put(lab["root"] / "instructions/core/modules/m/main.md", "---\nread_when: always\n---\nModule m.\n")
    put(
        lab["proj"] / "instructions/domain/agents/ProjBot.md",
        '---\nname: ProjBot\nicon: 🛠️\ndescription: Domain\nmodules:\n  - "@Root/instructions/core/modules/m"\n---\nDomain prompt.\n',
    )
    put(lab["other"] / "context.json", json.dumps({"version": 4, "agent": "GlobalBot"}))

    # 1. `GET /agents` lists all discovered agents; `?ticket=` filters UX visibility to ContextTree(ticket).
    all_agents = (await client.get("/agents")).json()["agents"]
    assert [(a["name"], a["visible"]) for a in all_agents] == [("GlobalBot", True), ("ProjBot", True)]

    for_prj = {a["name"]: a["visible"] for a in (await client.get("/agents?ticket=PRJ001")).json()["agents"]}
    assert for_prj == {"GlobalBot": True, "ProjBot": True}

    for_oth = {a["name"]: a["visible"] for a in (await client.get("/agents?ticket=OTH001")).json()["agents"]}
    assert for_oth == {"GlobalBot": True, "ProjBot": False}

    # 2. Bundle deploy `@Root/instructions/core` rebuilds GlobalBot, ProjBot (depends on module `m`), AND project `@Other`!
    res = await client.post("/deploy-instructions", json={"target": "@Root/instructions/core"})
    assert res.status_code == 200
    body = res.json()
    assert body["mode"] == "bundle"
    assert body["deployed"]["agents_deployed"] == ["GlobalBot", "ProjBot"]
    assert body["deployed"]["projects_deployed"] == [str(lab["other"])]
    assert (lab["service"].agents_root / "GlobalBot/.claude/agents/GlobalBot.md").is_file()
    assert (lab["service"].agents_root / "ProjBot/.claude/agents/ProjBot.md").is_file()
    assert (lab["other"] / ".claude/agents/GlobalBot.md").is_file()


@pytest.mark.asyncio
async def test_build_and_install_failures_match_across_transports(lab, client):
    from mcp.types import CallToolResult
    from tests.test_agent_deploy import put, snapshot

    ws = lab["proj"]
    bundle = ws / "instructions/domain"
    put(ws / "context.json", json.dumps({"version": 4, "agent": "Proj"}))
    put(
        bundle / "agents/Proj.md",
        '---\nname: Proj\nicon: 🛠️\ndescription: Proj\nmodules:\n  - "@Proj/instructions/domain/modules/unit"\n---\n# Test',
    )
    put(bundle / "agents/Proj-calibration.md", "---\nkey: k\n---\nShared reading")
    assert lab["service"]._calibration_file(str(ws)) == ("k", "Shared reading")
    put(bundle / "modules/unit/main.md", "oops")

    # 1. Build failure (422) on project deploy and isolated agent deploy.
    http = await client.post("/deploy-instructions", json={"target": "Proj"})
    assert http.status_code == 422 and http.json()["code"] == "AGENT_BUILD_ERROR"
    assert "@Proj/instructions/domain/modules/unit/main.md" in http.json()["error"]
    result = await mcp.call_tool("deploy_instructions", {"target": "Proj"})
    assert isinstance(result, CallToolResult) and result.isError
    assert result.content[0].text == http.json()["error"]
    assert not snapshot(ws)

    # 2. Install failure (500) on isolated agent environment when `.codex/config.toml` is broken.
    put(bundle / "modules/unit/main.md", "---\nread_when: testing\n---\nRead me")
    base_agent = lab["service"].agents_root / "Proj"
    put(base_agent / ".codex/config.toml", "invalid [")
    http = await client.post("/deploy-instructions", json={"target": "Proj"})
    assert http.status_code == 500 and http.json()["code"] == "AGENT_INSTALL_ERROR"
    assert "partial" in http.json()["error"]
    result = await mcp.call_tool("deploy_instructions", {"target": "Proj"})
    assert isinstance(result, CallToolResult) and result.isError
    assert result.content[0].text == http.json()["error"]


@pytest.mark.asyncio
async def test_project_manifest_rejects_object_agent_declaration(lab, client):
    from tests.test_agent_deploy import snapshot

    ws = lab["proj"]
    lab["service"].deploy_instructions("@Proj")
    before = snapshot(ws)
    config = json.loads((ws / "context.json").read_text(encoding="utf-8"))
    config["agent"] = {"name": "Proj", "workspace": "@Proj"}
    (ws / "context.json").write_text(json.dumps(config), encoding="utf-8")
    response = await client.post("/deploy-instructions", json={"target": "@Proj"})
    assert response.status_code == 422
    assert "agent name string" in response.json()["error"]
    assert snapshot(ws) == before


@pytest.mark.asyncio
class TestTabs:
    """An agent deploys to `@DuetData/agents/<Agent>` and `@DuetData/workspaces/bb/<code>/<ticket>/<agent>`."""

    @pytest.fixture
    def agent(self, lab, duet_data_builder):
        from tests.test_agent_deploy import put

        ws = lab["proj"]
        agent_file = ws / "instructions/domain/agents/Proj.md"
        put(agent_file, "---\nname: Proj\nicon: 🛠️\ndescription: Proj\n---\nversion one\n")
        workspaces_bb = duet_data_builder.get_repos_path().parent / "workspaces" / "bb"
        base_folder = lab["service"].agents_root / "Proj"
        for number in ("PRJ001", "ABCX02", "ABCX03"):
            code = number[:3]
            put(workspaces_bb / code / number / "tab.yaml", f"sectionId: sec_{number}")
            (workspaces_bb / code / number / "Proj").mkdir()
        (workspaces_bb / "PRJ/PRJ001/Other").mkdir()
        (workspaces_bb / "int_PRJ001/Proj").mkdir(parents=True)
        put(workspaces_bb / "tabs.yaml", "pinned: [PRJ001]\nactive: [ABCX02]\n")
        init_services(lab["service"], EntitiesService(lab["service"].db), time.time())

        def prompt(folder: Path) -> str | None:
            """The agent's own text, without the `# Workspace` section."""
            file = folder / ".claude" / "agents" / "Proj.md"
            if not file.is_file():
                return None
            return file.read_text(encoding="utf-8").split("\n# Workspace\n")[0].rstrip().rsplit("\n", 1)[-1]

        return agent_file, base_folder, workspaces_bb, prompt

    async def test_agent_deploy_reaches_base_and_the_tabs_on_the_bar(self, agent, lab, client):
        agent_file, base_folder, workspaces_bb, prompt = agent
        folders = [base_folder, workspaces_bb / "PRJ/PRJ001/Proj", workspaces_bb / "ABC/ABCX02/Proj"]
        for version in ("version one", "version two"):
            agent_file.write_text(f"---\nname: Proj\nicon: 🛠️\ndescription: Proj\n---\n{version}\n", encoding="utf-8")
            response = await client.post("/deploy-instructions", json={"agent": "Proj"})
            assert response.status_code == 200
            assert [prompt(f) for f in folders] == [version] * 3
        assert list((workspaces_bb / "PRJ/PRJ001/Other").iterdir()) == []
        assert prompt(workspaces_bb / "ABC/ABCX03/Proj") is None, "a tab in the Basket is updated when it comes back"
        assert list((workspaces_bb / "int_PRJ001/Proj").iterdir()) == []
        assert not any(p.is_symlink() for p in workspaces_bb.rglob("*"))

        # PRJ001 inherits workspace skills from Meta Root (`rootskill`) and `Proj` (`projskill`,
        # plus `sharedskill` overridden by descendant `Proj` with zero collision warnings!).
        tab_env = workspaces_bb / "PRJ/PRJ001/Proj"
        assert (tab_env / ".claude/skills/rootskill/SKILL.md").is_file()
        assert (tab_env / ".claude/skills/projskill/SKILL.md").is_file()
        assert "# proj-override" in (tab_env / ".claude/skills/sharedskill/SKILL.md").read_text(encoding="utf-8")

    async def test_a_ticket_limits_the_deploy_to_its_tab_and_bootstraps_base(self, agent, client):
        _, base_folder, workspaces_bb, prompt = agent
        response = await client.post("/deploy-instructions", json={"agent": "Proj", "ticket": "@abcx02"})
        assert response.status_code == 200
        assert prompt(workspaces_bb / "ABC/ABCX02/Proj") == "version one"
        assert prompt(base_folder) == "version one", "base folder is bootstrapped once if absent"
        assert prompt(workspaces_bb / "PRJ/PRJ001/Proj") is None

    CLIENT_FILES = (".claude/agents/Proj.md", ".codex/duet-instructions.md", ".agents/agents/Proj/agent.md")

    async def test_each_workspace_tab_gets_the_section_of_its_ticket(self, agent, lab, client):
        _, base_folder, workspaces_bb, _ = agent
        tabs = {"PRJ001": workspaces_bb / "PRJ/PRJ001/Proj", "ABCX02": workspaces_bb / "ABC/ABCX02/Proj"}
        (workspaces_bb / "int_notes/Proj").mkdir(parents=True)

        def texts(folder: Path) -> list[str]:
            return [(folder / name).read_text(encoding="utf-8") for name in self.CLIENT_FILES]

        for body in ({}, {"ticket": "PRJ001"}):
            response = await client.post("/deploy-instructions", json={"agent": "Proj", **body})
            assert response.status_code == 200
            for ticket, folder in tabs.items():
                section = lab["service"].tab_section(ticket)
                assert f"Workspace `{ticket}`" in section and "update_environment_directory" in section
                for text in texts(folder):
                    assert text.endswith(f"version one\n\n{section}")
            assert all(text.endswith("version one\n") for text in texts(base_folder))
        assert list((workspaces_bb / "int_notes/Proj").iterdir()) == []

    async def test_the_section_follows_the_ticket_and_unchanged_files_stay(self, agent, client, monkeypatch):
        _, _, workspaces_bb, _ = agent
        body = {"agent": "Proj", "ticket": "ABCX02"}
        files = [workspaces_bb / "ABC/ABCX02/Proj" / name for name in self.CLIENT_FILES]
        monkeypatch.setattr(OrientationService, "tab_context", lambda self, number: f"context of {number}")
        await client.post("/deploy-instructions", json=body)
        before = [f.stat().st_mtime_ns for f in files]
        await client.post("/deploy-instructions", json=body)
        assert [f.stat().st_mtime_ns for f in files] == before
        monkeypatch.setattr(OrientationService, "tab_context", lambda self, number: "another workspace")
        await client.post("/deploy-instructions", json=body)
        assert all("another workspace" in f.read_text(encoding="utf-8") and "context of" not in f.read_text(encoding="utf-8") for f in files)

    async def test_an_unknown_ticket_is_reported_in_the_section(self, agent, client):
        _, _, workspaces_bb, _ = agent
        await client.post("/deploy-instructions", json={"agent": "Proj", "ticket": "ABCX02"})
        text = (workspaces_bb / "ABC/ABCX02/Proj/.claude/agents/Proj.md").read_text(encoding="utf-8")
        assert "**Errors:**" in text and "ABCX02" in text

    async def test_unreadable_shelves_stop_only_the_tabs(self, agent, client, monkeypatch):
        from services.tickets.model import TicketStorageError
        _, base_folder, workspaces_bb, prompt = agent

        def unavailable(self, number):
            raise TicketStorageError("private data")

        monkeypatch.setattr(OrientationService, "tab_context", unavailable)
        for body in ({"ticket": "ABCX02"}, {}):
            response = await client.post("/deploy-instructions", json={"agent": "Proj", **body})
            assert response.status_code == 500
            assert "ticket shelves" in response.json()["error"] and "private data" not in response.json()["error"]
            assert prompt(workspaces_bb / "ABC/ABCX02/Proj") is None
        assert prompt(base_folder) == "version one"

    async def test_ticket_refusals(self, agent, client):
        _, _, workspaces_bb, _ = agent

        async def post(**body):
            payload = {"agent": "Proj", **body} if "target" not in body else body
            response = await client.post("/deploy-instructions", json=payload)
            return response.status_code, response.json()["error"]

        status, error = await post(ticket="ABCX09")
        assert status == 422 and "ABCX09 has no tab" in error
        assert not (workspaces_bb / "ABC/ABCX09").exists()
        for bad in ("", "nope", 7):
            assert (await post(ticket=bad))[0] == 400
        status, error = await post(target="@Root", ticket="PRJ001")
        assert status == 422 and "only an agent" in error

    async def test_broken_template_changes_nothing(self, agent, client):
        agent_file, _, workspaces_bb, prompt = agent
        body = {"agent": "Proj"}
        await client.post("/deploy-instructions", json=body)
        agent_file.write_text("---\nname: Proj\n---\n{{#open}} never closed\n", encoding="utf-8")
        for extra in ({}, {"ticket": "PRJ001"}):
            response = await client.post("/deploy-instructions", json={**body, **extra})
            assert response.status_code == 422 and "Mustache" in response.json()["error"]
        assert prompt(workspaces_bb / "PRJ/PRJ001/Proj") == "version one"

    async def test_one_bad_folder_does_not_hold_back_the_others(self, agent, client, tmp_path):
        _, base_folder, workspaces_bb, prompt = agent
        (tmp_path / "elsewhere").mkdir()
        (workspaces_bb / "PRJ/PRJ001/Proj/.claude").symlink_to(tmp_path / "elsewhere")
        response = await client.post("/deploy-instructions", json={"agent": "Proj"})
        assert response.status_code == 500 and "PRJ001" in response.json()["error"]
        assert prompt(base_folder) == prompt(workspaces_bb / "ABC/ABCX02/Proj") == "version one"
        assert list((tmp_path / "elsewhere").iterdir()) == []

    async def test_a_new_agent_gets_its_folder_only_when_it_builds(self, agent, client):
        agent_file, _, workspaces_bb, prompt = agent
        folder = workspaces_bb / "ABC/ABCX03/Proj"
        folder.rmdir()
        good = agent_file.read_text(encoding="utf-8")
        body = {"agent": "Proj", "ticket": "ABCX03"}
        agent_file.write_text("---\nname: Proj\n---\n{{#open}} never closed\n", encoding="utf-8")
        assert (await client.post("/deploy-instructions", json=body)).status_code == 422
        assert not folder.exists()
        agent_file.write_text(good, encoding="utf-8")
        response = await client.post("/deploy-instructions", json=body)
        assert response.json()["path"] == str(folder) and prompt(folder) == "version one"

    async def test_the_old_field_is_refused_before_anything_is_written(self, agent, client):
        _, _, workspaces_bb, prompt = agent
        response = await client.post("/deploy-instructions", json={"agent": "Proj", "focus_tab": "PRJ001"})
        assert response.status_code == 400 and "Update the Duet Shell plugin" in response.json()["error"]
        assert prompt(workspaces_bb / "PRJ/PRJ001/Proj") is None

    async def test_a_waiting_deploy_reads_the_sources_after_its_turn_comes(self, agent, client, monkeypatch):
        agent_file, _, workspaces_bb, prompt = agent
        body = {"agent": "Proj", "ticket": "PRJ001"}
        real, inside, release = orientation._deploy_agent_environment, threading.Event(), threading.Event()
        calls = []

        def held(spec, target, *args, **kwargs):
            if target.name == "Proj" and target.parent.name == "PRJ001":
                calls.append(None)
                if len(calls) == 1:
                    result = real(spec, target, *args, **kwargs)
                    inside.set()
                    assert release.wait(10)
                    return result
            return real(spec, target, *args, **kwargs)

        monkeypatch.setattr(orientation, "_deploy_agent_environment", held)
        first = asyncio.create_task(client.post("/deploy-instructions", json=body))
        assert await asyncio.to_thread(inside.wait, 10)
        second = asyncio.create_task(client.post("/deploy-instructions", json=body))
        await asyncio.sleep(0.1)
        assert len(calls) == 1, "deploys into one tab take turns"
        other = await client.post("/deploy-instructions", json={**body, "ticket": "ABCX02"})
        assert other.status_code == 200, "another tab doesn't wait"
        agent_file.write_text("---\nname: Proj\nicon: 🛠️\ndescription: Proj\n---\nversion two\n", encoding="utf-8")
        release.set()
        assert {(await first).status_code, (await second).status_code} == {200}
        assert prompt(workspaces_bb / "PRJ/PRJ001/Proj") == "version two"

    async def test_tool_has_target_only(self):
        tool = next(t for t in await mcp.list_tools() if t.name == "deploy_instructions")
        assert list(tool.inputSchema["properties"]) == ["target"]

    async def test_bundle_deploy_is_atomic_across_multiple_agents(self, agent, lab, client):
        from tests.test_agent_deploy import put

        ws = lab["proj"]
        aa_file = ws / "instructions/domain/agents/AA.md"
        zz_file = ws / "instructions/domain/agents/ZZ.md"
        put(aa_file, "---\nname: AA\ndescription: AA\n---\nv1\n")
        put(zz_file, "---\nname: ZZ\ndescription: ZZ\n---\nv1\n")
        res1 = await client.post("/deploy-instructions", json={"target": "@Proj/instructions/domain"})
        assert res1.status_code == 200

        base_aa = lab["service"].agents_root / "AA/.codex/duet-instructions.md"
        base_zz = lab["service"].agents_root / "ZZ/.codex/duet-instructions.md"
        assert base_aa.read_text(encoding="utf-8").strip().endswith("v1")
        assert base_zz.read_text(encoding="utf-8").strip().endswith("v1")

        # Update AA to v2 while introducing an undefined Mustache variable in ZZ.
        put(aa_file, "---\nname: AA\ndescription: AA\n---\nv2\n")
        put(zz_file, "---\nname: ZZ\ndescription: ZZ\n---\n{{undefined_var}}\n")
        res2 = await client.post("/deploy-instructions", json={"target": "@Proj/instructions/domain"})
        assert res2.status_code == 422
        # Neither AA nor ZZ was modified on disk.
        assert base_aa.read_text(encoding="utf-8").strip().endswith("v1")
        assert base_zz.read_text(encoding="utf-8").strip().endswith("v1")

    async def test_bundle_deploy_is_atomic_on_transitive_partial_and_dependent_changeset_errors(
        self, agent, lab, client
    ):
        from tests.test_agent_deploy import put

        root = lab["root"]
        ws = lab["proj"]
        shared_bundle = root / "instructions/shared"
        consumer_bundle = ws / "instructions/consumer"

        put(shared_bundle / "parts/TXT-core.md", "core-v1\n")
        put(shared_bundle / "agents/AA.md", "---\nname: AA\ndescription: AA\n---\nAA-v1 {{> @Root/instructions/shared/parts/TXT-core.md}}\n")
        put(consumer_bundle / "parts/TXT-call.md", "call -> {{> @Root/instructions/shared/parts/TXT-core.md}}\n")
        put(
            consumer_bundle / "agents/Indirect.md",
            "---\nname: Indirect\ndescription: Indirect\n---\n{{> @Proj/instructions/consumer/parts/TXT-call.md}}\n",
        )

        r1 = await client.post("/deploy-instructions", json={"target": "@Root/instructions/shared"})
        assert r1.status_code == 200
        base_aa = lab["service"].agents_root / "AA/.codex/duet-instructions.md"
        base_indirect = lab["service"].agents_root / "Indirect/.codex/duet-instructions.md"
        assert "AA-v1 core-v1" in base_aa.read_text(encoding="utf-8")
        assert "call -> core-v1" in base_indirect.read_text(encoding="utf-8")

        # 1. Introduce an undefined Mustache variable in TXT-core.md while bumping AA (removing TXT-core from AA so AA itself compiles!).
        put(shared_bundle / "agents/AA.md", "---\nname: AA\ndescription: AA\n---\nAA-v2\n")
        put(shared_bundle / "parts/TXT-core.md", "core-v2 {{missing_var}}\n")
        r_broken_indirect = await client.post("/deploy-instructions", json={"target": "@Root/instructions/shared"})
        assert r_broken_indirect.status_code == 422
        # AA stayed on v1 because Indirect (which transitively includes TXT-core.md via TXT-call.md) failed pre-flight!
        assert "AA-v1 core-v1" in base_aa.read_text(encoding="utf-8")

        # 2. Fix TXT-core.md, but add an invalid changeset to consumer_bundle (`Indirect`'s bundle).
        put(shared_bundle / "parts/TXT-core.md", "core-v2\n")
        put(
            consumer_bundle / "changeset/2026/11/30/1738_Bad.md",
            "---\ntimezone: NOT_A_TZ\naffects:\n  - agents/Indirect\n---\nBroken.\n",
        )
        r_broken_cs = await client.post("/deploy-instructions", json={"target": "@Root/instructions/shared"})
        assert r_broken_cs.status_code == 422
        assert "AA-v1 core-v1" in base_aa.read_text(encoding="utf-8")

        # 3. Repair the changeset -> both AA and Indirect advance atomically to v2.
        put(
            consumer_bundle / "changeset/2026/11/30/1738_Bad.md",
            "---\ntimezone: America/Vancouver\naffects:\n  - agents/Indirect\n---\nFixed.\n",
        )
        r_ok = await client.post("/deploy-instructions", json={"target": "@Root/instructions/shared"})
        assert r_ok.status_code == 200
        assert "AA-v2" in base_aa.read_text(encoding="utf-8")
        assert "call -> core-v2" in base_indirect.read_text(encoding="utf-8")

    async def test_bundle_deploy_refreshes_bar_tabs_inheriting_standalone_skill_and_honors_visible_false(
        self, agent, lab, client
    ):
        from tests.test_agent_deploy import put

        ws = lab["proj"]
        root = lab["root"]
        mod_file = root / "instructions/lib/modules/shared-skill/main.md"
        put(mod_file, "---\nread_when: shared\ndescription: shared\n---\nU1\n")
        put(
            ws / "instructions/domain/agents/HiddenProbe.md",
            "---\nname: HiddenProbe\nvisible: false\n---\nHidden\n",
        )
        put(
            ws / "instructions/domain/agents/HiddenProbe-calibration.md",
            "---\nkey: k\n---\nCalib\n",
        )

        cfg = json.loads((ws / "context.json").read_text(encoding="utf-8"))
        cfg["skills"] = ["@Root/instructions/lib/modules/shared-skill"]
        (ws / "context.json").write_text(json.dumps(cfg), encoding="utf-8")

        _, _, workspaces_bb, _ = agent
        r_init = await client.post("/deploy-instructions", json={"agent": "Proj", "ticket": "PRJ001"})
        assert r_init.status_code == 200
        tab_skill = workspaces_bb / "PRJ/PRJ001/Proj/.agents/skills/shared-skill/SKILL.md"
        assert "U1" in tab_skill.read_text(encoding="utf-8")

        agents_resp = (await client.get("/agents?ticket=PRJ001")).json()["agents"]
        by_name = {a["name"]: a for a in agents_resp}
        assert by_name["Proj"]["visible"] is True
        assert by_name["HiddenProbe"]["visible"] is False

        res_hint = lab["service"].resolve_paths(["@HiddenProbe/INDEX.md"])[0]
        assert res_hint.error_code == "unknown_head"
        assert "@Proj/instructions/domain/agents/HiddenProbe.md" in res_hint.error

        put(mod_file, "---\nread_when: shared\ndescription: shared\n---\nU2\n")
        r_bundle = await client.post("/deploy-instructions", json={"target": "@Root/instructions/lib"})
        assert r_bundle.status_code == 200
        assert "U2" in (ws / ".agents/skills/shared-skill/SKILL.md").read_text(encoding="utf-8")
        assert "U2" in tab_skill.read_text(encoding="utf-8")
