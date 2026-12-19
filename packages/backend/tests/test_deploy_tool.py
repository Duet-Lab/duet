"""Tests for deploying instructions by alpha path and through the MCP tool (DUE062).

`OrientationService.deploy_instructions` resolves alpha paths before it picks the
workspace, so the HTTP endpoint and the `deploy_instructions` MCP tool, which both
call it, accept absolute paths and alpha paths alike. The tool is a synchronous
wrapper: FastMCP calls it on the event loop, as the HTTP handler calls the
service, so deploys never run at the same time.
"""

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
from services.entities import EntitiesService
from services.orientation import OrientationService
from tests.fixtures import ManifestBuilder


def _skill(folder: Path, name: str) -> None:
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(f"# {name}", encoding="utf-8")


@pytest.fixture
def lab(db, duet_data_builder, monkeypatch) -> dict:
    """A meta root workspace `Root` and a workspace `Proj` under it, each with one skill.

    `Proj` has the ticket code PRJ and a ticket PRJ001; the repos dir holds `Duet.git`.
    """
    builder = duet_data_builder
    builder.add_root_workspace("Root")
    builder.add_repo("Duet")
    builder.build(monkeypatch)

    root = builder.get_root_workspace_path(0)
    _skill(root / "_src" / "rootskill", "rootskill")
    ManifestBuilder.workspace(root, "Root", meta=True, skills=["@Root/_src/rootskill"])

    proj = root / "Proj"
    _skill(proj / "_src" / "projskill", "projskill")
    ManifestBuilder.workspace(proj, "Proj", ticket_code="PRJ", skills=["@Proj/_src/projskill"])
    (proj / "work" / "PRJ001_Thing").mkdir(parents=True)

    Scanner(db, repos_path=builder.get_repos_path()).scan()
    service = OrientationService(db)
    init_services(service, EntitiesService(db), time.time())
    return {"root": root, "proj": proj, "service": service}


def _deployed_skills(report: dict) -> list[str]:
    assert report["status"] == "ok", report
    return report["deployed"]["skills_deployed"]


class TestAlphaPaths:
    def test_alpha_path_of_the_workspace_folder_deploys_it(self, lab: dict) -> None:
        report = lab["service"].deploy_instructions("@Proj")
        assert _deployed_skills(report) == ["projskill"]
        assert (lab["proj"] / ".claude" / "skills" / "projskill" / "SKILL.md").is_file()

    @pytest.mark.parametrize("path", [
        "@Proj/_src/projskill", "@Proj/missing/file.md", "@PRJ001", "@PRJ001/notes.md",
    ])
    def test_folder_inside_a_workspace_deploys_nothing(self, lab: dict, path: str) -> None:
        """A ticket folder, a subfolder or a file of a workspace is no workspace folder."""
        report = lab["service"].deploy_instructions(path)
        assert report == {"status": "unknown", "reason": "not_a_workspace_folder"}
        assert not (lab["proj"] / ".claude").exists()

    @pytest.mark.parametrize("inside", ["work/PRJ001_Thing", "Area", "Area/deeper"])
    def test_absolute_folder_inside_a_workspace_deploys_nothing(self, lab: dict,
                                                                inside: str) -> None:
        folder = lab["proj"] / inside
        folder.mkdir(parents=True, exist_ok=True)
        report = lab["service"].deploy_instructions(str(folder))
        assert report == {"status": "unknown", "reason": "not_a_workspace_folder"}
        assert not (lab["proj"] / ".claude").exists()

    def test_absolute_path_still_works(self, lab: dict) -> None:
        report = lab["service"].deploy_instructions(str(lab["proj"]))
        assert _deployed_skills(report) == ["projskill"]

    @pytest.mark.parametrize("path", ["@Missing", "@Duet.git", "@PRJ999", "@Proj/../x"])
    def test_path_without_workspace(self, lab: dict, path: str) -> None:
        report = lab["service"].deploy_instructions(path)
        assert report == {"status": "unknown", "reason": "not_a_workspace_folder"}


@pytest.mark.asyncio
class TestEntries:
    async def test_http_accepts_alpha_paths(self, lab: dict, client: AsyncClient) -> None:
        init_services(lab["service"], EntitiesService(lab["service"].db), time.time())
        response = await client.post("/deploy-instructions", json={"workspace_path": "@Proj"})
        assert response.status_code == 200
        assert _deployed_skills(response.json()) == ["projskill"]

    async def test_tool_returns_the_http_report(self, lab: dict, client: AsyncClient) -> None:
        init_services(lab["service"], EntitiesService(lab["service"].db), time.time())
        http = (await client.post("/deploy-instructions",
                                  json={"workspace_path": "@Proj"})).json()
        result = await mcp.call_tool("deploy_instructions", {"workspace_path": "@Proj"})
        content = result[0] if isinstance(result, tuple) else result
        assert json.loads(content[0].text) == http

    async def test_bad_change_file_is_an_error_in_both(self, lab: dict, client: AsyncClient) -> None:
        init_services(lab["service"], EntitiesService(lab["service"].db), time.time())
        bad = lab["proj"] / "instructions/changeset/2026/11/30/1738_Bad.md"
        bad.parent.mkdir(parents=True)
        bad.write_text("---\ntimezone: America/Vancouver\n---\n", encoding="utf-8")
        text = "Error: @Proj/instructions/changeset/2026/11/30/1738_Bad.md: 'affects' must be"

        response = await client.post("/deploy-instructions", json={"workspace_path": "@Proj"})
        assert response.status_code == 422
        assert response.json()["error"].startswith(text)

        result = await mcp.call_tool("deploy_instructions", {"workspace_path": "@Proj"})
        assert result.isError
        assert result.content[0].text.startswith(text)
        assert not (lab["proj"] / ".claude").exists()

    async def test_tool_and_http_deploys_run_one_at_a_time(
        self, lab: dict, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        service = lab["service"]
        init_services(service, EntitiesService(service.db), time.time())
        lock = threading.Lock()
        running = 0
        peak = 0

        def slow_deploy(path: str, focus_tab: str | None = None) -> dict:
            nonlocal running, peak
            with lock:
                running += 1
                peak = max(peak, running)
            time.sleep(0.05)
            with lock:
                running -= 1
            return {"status": "unknown", "reason": "not_a_workspace_folder"}

        monkeypatch.setattr(service, "deploy_instructions", slow_deploy)
        await asyncio.gather(
            mcp.call_tool("deploy_instructions", {"workspace_path": "@Proj"}),
            client.post("/deploy-instructions", json={"workspace_path": "@Proj"}),
            mcp.call_tool("deploy_instructions", {"workspace_path": "@Root"}),
        )
        assert peak == 1


@pytest.mark.asyncio
async def test_build_and_install_failures_match_across_transports(lab, client):
    from mcp.types import CallToolResult
    from tests.test_agent_deploy import put, snapshot

    ws = lab["proj"]
    config = json.loads((ws / "context.json").read_text())
    config.pop("skills")
    config["workspace_type"] = "agent"
    config["agent"] = {"name":"Proj", "workspace":"@Proj", "sysprompt":"@Proj/msg.md",
                       "boot-skill":{"path":"@Proj/task.md", "modules":["@Proj/unit"]}}
    put(ws / "context.json", json.dumps(config))
    put(ws / "msg.md", "---\nname: Proj\n---\n# Test")
    put(ws / "msg-calibration.md", "---\nkey: k\n---\nShared reading")
    assert lab["service"]._calibration_file(str(ws)) == ("k", "Shared reading")
    put(ws / "task.md", "---\nname: task\ndescription: boot\n---\nBoot")
    put(ws / "unit/main.md", "oops")
    args = {"workspace_path": "@Proj"}
    for status, code, text in [(422, "AGENT_BUILD_ERROR", "@Proj/unit/main.md"),
                               (500, "AGENT_INSTALL_ERROR", "partial")]:
        http = await client.post("/deploy-instructions", json=args)
        assert http.status_code == status and http.json()["code"] == code
        assert text in http.json()["error"]
        result = await mcp.call_tool("deploy_instructions", args)
        assert isinstance(result, CallToolResult) and result.isError
        assert result.content[0].text == http.json()["error"]
        if status == 422:
            assert not snapshot(ws)
            put(ws / "unit/main.md", "---\nread_when: testing\n---\nRead me")
            put(ws / ".codex/config.toml", "invalid [")


@pytest.mark.asyncio
async def test_ordinary_workspace_cannot_install_an_agent(lab, client):
    from tests.test_agent_deploy import snapshot

    ws = lab["proj"]
    args = {"workspace_path": "@Proj"}
    lab["service"].deploy_instructions(**args)
    before = snapshot(ws)
    config = json.loads((ws / "context.json").read_text())
    config["agent"] = {"name": "Proj", "workspace": "@Proj"}
    (ws / "context.json").write_text(json.dumps(config))
    response = await client.post("/deploy-instructions", json=args)
    assert response.status_code == 422
    assert "ordinary workspaces cannot declare agent" in response.json()["error"]
    assert snapshot(ws) == before


@pytest.mark.asyncio
class TestIntentFolders:
    """An agent lives in its workspace and in `intents/bb/int_<ticket>/<agent>` of this machine."""

    @pytest.fixture
    def agent(self, lab, duet_data_builder):
        from tests.test_agent_deploy import put

        ws = lab["proj"]
        config = {"version": 4, "workspace_type": "agent",
                  "agent": {"name": "Proj", "workspace": "@Proj", "sysprompt": "@Proj/msg.md",
                            "boot-skill": {"path": "@Proj/task.md", "modules": []}}}
        put(ws / "context.json", json.dumps(config))
        put(ws / "msg.md", "---\nname: Proj\n---\nversion one\n")
        put(ws / "task.md", "---\nname: task\ndescription: boot\n---\nBoot\n")
        intents = duet_data_builder.get_repos_path().parent / "intents" / "bb"
        for tab in ("int_ABCX01", "int_ABCX02"):
            (intents / tab / "Proj").mkdir(parents=True)
        (intents / "int_ABCX01" / "Other").mkdir()
        put(intents / "ABCX01 Tab.yaml", "ticket: ABCX01")
        init_services(lab["service"], EntitiesService(lab["service"].db), time.time())

        def prompt(folder: Path) -> str | None:
            """The agent's own text, without the section of the intent."""
            file = folder / ".claude" / "agents" / "Proj.md"
            if not file.is_file():
                return None
            return file.read_text().split("\n# Intent Tab\n")[0].rstrip().rsplit("\n", 1)[-1]
        return ws, intents, prompt

    async def test_agent_deploy_reaches_every_folder(self, agent, client):
        ws, intents, prompt = agent
        folders = [ws, intents / "int_ABCX01/Proj", intents / "int_ABCX02/Proj"]
        for version in ("version one", "version two"):
            (ws / "msg.md").write_text(f"---\nname: Proj\n---\n{version}\n")
            response = await client.post("/deploy-instructions", json={"workspace_path": "@Proj"})
            assert response.status_code == 200
            assert [prompt(f) for f in folders] == [version] * 3
        assert list((intents / "int_ABCX01/Other").iterdir()) == []
        assert not any(p.is_symlink() for p in intents.rglob("*"))

    async def test_focus_tab_touches_one_folder(self, agent, client):
        ws, intents, prompt = agent
        response = await client.post("/deploy-instructions",
                                     json={"workspace_path": "@Proj", "focus_tab": "@abcx02"})
        assert response.status_code == 200
        assert prompt(intents / "int_ABCX02/Proj") == "version one"
        assert prompt(ws) is None and prompt(intents / "int_ABCX01/Proj") is None

    CLIENT_FILES = (".claude/agents/Proj.md", ".codex/duet-instructions.md", ".agents/agents/Proj/agent.md")

    async def test_each_intent_gets_the_section_of_its_ticket(self, agent, lab, client):
        ws, intents, _ = agent
        tabs = {ticket: intents / f"int_{ticket}/Proj" for ticket in ("ABCX01", "ABCX02")}
        (intents / "int_notes/Proj").mkdir(parents=True)

        def texts(folder: Path) -> list[str]:
            return [(folder / name).read_text() for name in self.CLIENT_FILES]

        for body in ({}, {"focus_tab": "ABCX01"}):
            response = await client.post("/deploy-instructions", json={"workspace_path": "@Proj", **body})
            assert response.status_code == 200
            for ticket, folder in tabs.items():
                section = lab["service"].tab_section(ticket)
                assert f"Intent Tab `{ticket}`" in section and "update_environment_directory" in section
                for text in texts(folder):
                    assert text.endswith(f"version one\n\n{section}")
            assert all(text.endswith("version one\n") for text in texts(ws))
        assert list((intents / "int_notes/Proj").iterdir()) == []

    async def test_the_section_follows_the_ticket_and_unchanged_files_stay(self, agent, client, monkeypatch):
        _, intents, _ = agent
        body = {"workspace_path": "@Proj", "focus_tab": "ABCX01"}
        files = [intents / "int_ABCX01/Proj" / name for name in self.CLIENT_FILES]
        monkeypatch.setattr(OrientationService, "tab_context", lambda self, number: f"context of {number}")
        await client.post("/deploy-instructions", json=body)
        before = [f.stat().st_mtime_ns for f in files]
        await client.post("/deploy-instructions", json=body)
        assert [f.stat().st_mtime_ns for f in files] == before
        monkeypatch.setattr(OrientationService, "tab_context", lambda self, number: "another workspace")
        await client.post("/deploy-instructions", json=body)
        assert all("another workspace" in f.read_text() and "context of" not in f.read_text() for f in files)

    async def test_an_unknown_ticket_is_reported_in_the_section(self, agent, client):
        _, intents, _ = agent
        await client.post("/deploy-instructions", json={"workspace_path": "@Proj", "focus_tab": "ABCX01"})
        text = (intents / "int_ABCX01/Proj/.claude/agents/Proj.md").read_text()
        assert "**Errors:**" in text and "ABCX01" in text

    async def test_unreadable_shelves_stop_only_the_intents(self, agent, client, monkeypatch):
        from services.tickets.model import TicketStorageError
        ws, intents, prompt = agent

        def unavailable(self, number):
            raise TicketStorageError("private data")

        monkeypatch.setattr(OrientationService, "tab_context", unavailable)
        for body in ({"focus_tab": "ABCX01"}, {}):
            response = await client.post("/deploy-instructions", json={"workspace_path": "@Proj", **body})
            assert response.status_code == 500
            assert "ticket shelves" in response.json()["error"] and "private data" not in response.json()["error"]
            assert prompt(intents / "int_ABCX01/Proj") is None
        assert prompt(ws) == "version one"

    async def test_focus_tab_refusals(self, agent, lab, client):
        ws, intents, _ = agent
        async def post(**body):
            response = await client.post("/deploy-instructions", json={"workspace_path": "@Proj", **body})
            return response.status_code, response.json()["error"]
        status, error = await post(focus_tab="ABCX09")
        assert status == 422 and "no folder in ABCX09" in error
        assert not (intents / "int_ABCX09").exists()
        for bad in ("", "nope", 7):
            assert (await post(focus_tab=bad))[0] == 400
        status, error = await post(workspace_path="@Root", focus_tab="ABCX01")
        assert status == 422 and "only an agent" in error

    async def test_broken_template_changes_nothing(self, agent, client):
        ws, intents, prompt = agent
        body = {"workspace_path": "@Proj"}
        await client.post("/deploy-instructions", json=body)
        (ws / "msg.md").write_text("---\nname: Proj\n---\n{{#open}} never closed\n")
        for extra in ({}, {"focus_tab": "ABCX01"}):
            response = await client.post("/deploy-instructions", json={**body, **extra})
            assert response.status_code == 422 and "Mustache" in response.json()["error"]
        assert prompt(intents / "int_ABCX01/Proj") == "version one"

    async def test_one_bad_folder_does_not_hold_back_the_others(self, agent, client, tmp_path):
        ws, intents, prompt = agent
        (tmp_path / "elsewhere").mkdir()
        (intents / "int_ABCX01/Proj/.claude").symlink_to(tmp_path / "elsewhere")
        response = await client.post("/deploy-instructions", json={"workspace_path": "@Proj"})
        assert response.status_code == 500 and "int_ABCX01" in response.json()["error"]
        assert prompt(ws) == prompt(intents / "int_ABCX02/Proj") == "version one"
        assert list((tmp_path / "elsewhere").iterdir()) == []

    async def test_tool_has_no_focus_tab(self):
        tool = next(t for t in await mcp.list_tools() if t.name == "deploy_instructions")
        assert list(tool.inputSchema["properties"]) == ["workspace_path"]
