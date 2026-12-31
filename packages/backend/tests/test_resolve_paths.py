"""Tests for alpha-path resolution behind the `resolve_paths` MCP tool.

The resolver works over a workspace list and a repos dir, so these tests build
a small tree in tmp_path: repos, a workspace with a ticket code and tickets in
every status folder, a workspace without a code, and a workspace with another
code. They pin what the agent gets: the absolute path, the ticket's work type and
state, the nearest folder for a missing file, and a reason for every failure.
"""

import asyncio
import json
import sys
import unicodedata
from pathlib import Path

import pytest
from mcp.shared.exceptions import McpError

sys.path.insert(0, str(Path(__file__).parent.parent))

from mcp_handler import mcp
from mcp_handler import resolve_paths as resolve_paths_tool
from duet.core.services.at_paths import resolve_at_path
from duet.core.services.resolve_paths import (
    WorkspaceRef,
    describe_ticket,
    find_ticket_folders,
    locate_paths,
    render_markdown,
    resolve_paths,
)


def _manifest(folder: Path, name: str, ticket_code: str | None = None, **fields) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    data = {"version": 4, **fields}
    (folder / "context.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    code = f"ticket-code: {ticket_code}\n" if ticket_code else ""
    (folder / "INDEX.md").write_text(
        f"---\nfolder-type: project\nname: {json.dumps(name, ensure_ascii=False)}\n{code}---\n",
        encoding="utf-8")


def _dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path


@pytest.fixture
def tree(tmp_path: Path) -> dict:
    repos = _dir(tmp_path / "repos")
    _dir(repos / "Duet.git" / "spec")
    (repos / "Duet.git" / "spec" / "PRODUCT.md").write_text("x", encoding="utf-8")

    lab = tmp_path / "Drive" / "!МетаЛаб" / "DuetLab"
    _manifest(lab, "DuetLab", ticket_code="DUE")
    (lab / "README.md").write_text("x", encoding="utf-8")
    alpha = _dir(lab / "work" / "DUE009_AlphaPaths")
    (alpha / "INDEX.md").write_text("x", encoding="utf-8")
    _dir(alpha / "archive" / "DUE777_Inner")  # inside a ticket: never searched
    _dir(lab / "work" / "DUEX01_ShellPrototype")
    _dir(lab / "work" / "DUEA01_Weekly")
    _dir(lab / "archive" / "202609" / "DUE002_DuetChat")
    _dir(lab / "archive" / "202609" / "DUEX02_OldProgram")
    _dir(lab / "backlog" / "shell" / "DUE008_Blockers")

    meta = tmp_path / "Drive" / "!МетаЛаб"
    _manifest(meta, "МетаЛаб")

    game = tmp_path / "Drive" / "Stardew_Valley"
    _manifest(game, "Stardew_Valley")
    _dir(game / "archive" / "2026" / "09" / "VAL001_первые_скачивания")

    sub = tmp_path / "Drive" / "Subjectum"
    _manifest(sub, "Subjectum", ticket_code="SBT")
    _dir(sub / "work" / "QQQ001_Stray")

    family = tmp_path / "Drive" / "Семейный ЛикБез"
    _manifest(family, "Семейный ЛикБез")

    workspaces = [
        WorkspaceRef("МетаЛаб", meta),
        WorkspaceRef("DuetLab", lab),
        WorkspaceRef("Stardew_Valley", game),
        WorkspaceRef("Subjectum", sub),
        WorkspaceRef("Семейный ЛикБез", family),
    ]
    return {"repos": repos, "workspaces": workspaces, "lab": lab, "game": game, "sub": sub}


def _one(tree: dict, path: str):
    return resolve_paths([path], tree["repos"], tree["workspaces"])[0]


class TestWorkspaceAndRepoPaths:
    """`@<repo>.git/...` and `@<workspace>/...` resolve to existing paths."""

    def test_repo_path(self, tree: dict) -> None:
        res = _one(tree, "@Duet.git/spec/PRODUCT.md")
        assert res.absolute == (tree["repos"] / "Duet.git/spec/PRODUCT.md").resolve()
        assert res.exists and res.error is None

    def test_workspace_path(self, tree: dict) -> None:
        res = _one(tree, "@DuetLab/README.md")
        assert res.absolute == (tree["lab"] / "README.md").resolve()
        assert res.exists

    def test_workspace_root_with_cyrillic_name(self, tree: dict) -> None:
        res = _one(tree, "@МетаЛаб")
        assert res.absolute == (tree["lab"].parent).resolve()

    def test_nfd_input_matches_nfc_name(self, tree: dict) -> None:
        res = _one(tree, unicodedata.normalize("NFD", "@Семейный ЛикБез"))
        assert res.error is None and res.exists

    def test_trailing_slash(self, tree: dict) -> None:
        assert _one(tree, "@DuetLab/").absolute == tree["lab"].resolve()


class TestMissingFile:
    """A missing file still gets its path, plus the nearest existing folder."""

    def test_path_given_and_nearest_named(self, tree: dict) -> None:
        res = _one(tree, "@DuetLab/нет/файл.md")
        assert res.error is None
        assert res.absolute == (tree["lab"] / "нет" / "файл.md").resolve()
        assert not res.exists
        assert res.nearest == ("@DuetLab", tree["lab"].resolve())

    def test_nearest_is_deepest_existing(self, tree: dict) -> None:
        res = _one(tree, "@DuetLab/work/новый.md")
        assert res.nearest[0] == "@DuetLab/work"

    def test_rendered_with_both_paths(self, tree: dict) -> None:
        out = render_markdown([_one(tree, "@DuetLab/нет.md")])
        assert "Doesn't exist yet. Nearest existing folder: `@DuetLab`" in out
        assert f"`{tree['lab'] / 'нет.md'}`" in out and f"`{tree['lab']}`" in out


class TestTickets:
    """`@<ticket>` resolves wherever the folder lies; state is the status dir."""

    def test_ticket_in_work(self, tree: dict) -> None:
        res = _one(tree, "@DUE009/INDEX.md")
        assert res.absolute == (tree["lab"] / "work/DUE009_AlphaPaths/INDEX.md").resolve()
        assert res.ticket.state == "active" and res.ticket.letter == ""
        assert describe_ticket(res.ticket) == "Task DUE009, in work. Owner project: DuetLab."

    def test_ticket_in_archive_month_folder(self, tree: dict) -> None:
        res = _one(tree, "@DUE002")
        assert res.ticket.state == "closed"
        assert res.ticket.archive_month == (2026, 9)
        assert describe_ticket(res.ticket) == "Task DUE002, closed (archived September 2026). Owner project: DuetLab."

    def test_ticket_in_backlog_section(self, tree: dict) -> None:
        res = _one(tree, "@DUE008")
        assert res.absolute.name == "DUE008_Blockers"
        assert describe_ticket(res.ticket) == "Task DUE008, in backlog. Owner project: DuetLab."

    def test_program_and_routine_work_types(self, tree: dict) -> None:
        assert describe_ticket(_one(tree, "@DUEX01").ticket) == "Initiative DUEX01, in work. Owner project: DuetLab."
        assert describe_ticket(_one(tree, "@DUEX02").ticket).startswith("Initiative DUEX02, closed (archived")
        assert describe_ticket(_one(tree, "@DUEA01").ticket) == "Routine DUEA01, in work. Owner project: DuetLab."

    def test_missing_file_inside_ticket(self, tree: dict) -> None:
        res = _one(tree, "@DUE009/новое/отчёт.md")
        assert res.ticket is not None and not res.exists
        assert res.nearest[0] == "@DUE009"

    def test_year_month_archive_after_code_added(self, tree: dict) -> None:
        """Codes are read live: adding the line makes the next call resolve."""
        assert _one(tree, "@VAL001").error_code == "ticket_code_unregistered"
        _manifest(tree["game"], "Stardew_Valley", ticket_code="VAL")
        res = _one(tree, "@VAL001")
        assert res.error is None
        assert describe_ticket(res.ticket) == "Task VAL001, closed (archived September 2026). Owner project: Stardew_Valley."

    def test_ticket_not_found_in_owner(self, tree: dict) -> None:
        res = _one(tree, "@DUE099")
        assert res.error_code == "ticket_not_found"
        assert "ticket DUE099 not found in DuetLab" in res.error

    def test_never_searches_inside_another_ticket(self, tree: dict) -> None:
        assert find_ticket_folders(tree["lab"], "DUE777") == []

    def test_two_folders_with_one_number_refused(self, tree: dict) -> None:
        _dir(tree["lab"] / "backlog" / "DUE009_Copy")
        res = _one(tree, "@DUE009")
        assert res.error_code == "ticket_ambiguous"
        assert "DUE009_AlphaPaths" in res.error and "DUE009_Copy" in res.error

    def test_rendered_section(self, tree: dict) -> None:
        out = render_markdown([_one(tree, "@DUE002")])
        lines = out.split("\n")
        assert lines[0] == "### @DUE002"
        assert lines[2] == f"`{tree['lab'] / 'archive' / '202609' / 'DUE002_DuetChat'}`"
        assert lines[4] == "Task DUE002, closed (archived September 2026). Owner project: DuetLab."


class TestTicketCodes:
    """A ticket code resolves only through exactly one workspace."""

    def test_unregistered_code_points_to_index(self, tree: dict) -> None:
        res = _one(tree, "@VAL001")
        assert res.error_code == "ticket_code_unregistered"
        assert "no project has ticket code VAL" in res.error
        assert "is in Stardew_Valley" in res.error
        assert "`ticket-code: VAL` to the frontmatter of" in res.error
        assert str(tree["game"] / "INDEX.md") in res.error

    def test_inherit_is_not_a_code(self, tree: dict) -> None:
        """A desk's `inherit` never owns ticket folders: the code must be its own."""
        _manifest(tree["game"], "Stardew_Valley", ticket_code="inherit")
        res = _one(tree, "@VAL001")
        assert res.error_code == "ticket_code_unregistered"

    def test_unregistered_code_folder_in_workspace_with_other_code(self, tree: dict) -> None:
        res = _one(tree, "@QQQ001")
        assert res.error_code == "ticket_code_unregistered"
        assert "whose ticket code is SBT" in res.error
        assert "ticket-code" not in res.error

    def test_unregistered_code_and_no_folder(self, tree: dict) -> None:
        res = _one(tree, "@ZZZ001")
        assert res.error_code == "ticket_code_unregistered"
        assert "No project has a ticket folder ZZZ001_*" in res.error

    def test_code_declared_twice_is_refused(self, tree: dict) -> None:
        _manifest(tree["sub"], "Subjectum", ticket_code="DUE")
        res = _one(tree, "@DUE009")
        assert res.error_code == "ticket_code_conflict"
        assert "DuetLab" in res.error and "Subjectum" in res.error


class TestRefusals:
    """Addresses that cannot resolve say why."""

    def test_not_an_alpha_path(self, tree: dict) -> None:
        for raw in ("DuetLab/README.md", "@", "@/abs", ""):
            assert _one(tree, raw).error_code == "not_alpha_path", raw

    def test_unknown_head_suggests_exact_name(self, tree: dict) -> None:
        res = _one(tree, "@duetlab/README.md")
        assert res.error_code == "unknown_head"
        assert "`@DuetLab`" in res.error

    def test_dot_segments_refused(self, tree: dict) -> None:
        """No `.` or `..` anywhere: `@..` once reached the parent of the repos dir."""
        for raw in ("@DuetLab/../x", "@DUE009/../../README.md", "@Duet.git/spec/../spec",
                    "@..", "@../data/entities.db", "@.", "@./Duet.git", "@DuetLab/./x",
                    "@DuetLab\\..\\x"):
            res = _one(tree, raw)
            assert res.error_code == "dot_segment", raw
            assert res.absolute is None, raw

    def test_symlink_out_of_the_root_refused(self, tree: dict, tmp_path: Path) -> None:
        outside = _dir(tmp_path / "outside")
        (tree["lab"] / "link").symlink_to(outside, target_is_directory=True)
        assert _one(tree, "@DuetLab/link/x").error_code == "escapes_root"

    def test_one_failure_does_not_stop_the_rest(self, tree: dict) -> None:
        results = resolve_paths(["@nope", "@DuetLab"], tree["repos"], tree["workspaces"])
        assert results[0].error and results[1].error is None
        out = render_markdown(results)
        assert out.index("### @nope") < out.index("### @DuetLab")


class TestDataFolder:
    """`@DuetData/...` is the Duet data folder, the address orientation and the
    Intent Tab section hand to agents."""

    def _resolve(self, tree: dict, *paths: str, workspaces=None):
        data = tree["repos"].parent
        return resolve_paths(list(paths), tree["repos"],
                             tree["workspaces"] if workspaces is None else workspaces,
                             data_path=data)

    def test_bare_head_and_inside(self, tree: dict) -> None:
        data = tree["repos"].parent
        bare, repo_file = self._resolve(tree, "@DuetData", "@DuetData/repos/Duet.git/spec/PRODUCT.md")
        assert bare.absolute == data and bare.exists and bare.error is None
        assert repo_file.absolute == data / "repos/Duet.git/spec/PRODUCT.md" and repo_file.exists

    def test_missing_file_gives_nearest_folder(self, tree: dict) -> None:
        (res,) = self._resolve(tree, "@DuetData/repos/new/notes.md")
        assert not res.exists and res.error is None
        assert res.nearest == ("@DuetData/repos", tree["repos"])

    def test_dot_segments_refused(self, tree: dict) -> None:
        (res,) = self._resolve(tree, "@DuetData/../x")
        assert res.error_code == "dot_segment" and res.absolute is None

    def test_wins_over_a_workspace_of_the_same_name(self, tree: dict, tmp_path: Path) -> None:
        impostor = _dir(tmp_path / "Drive" / "DuetData")
        (res,) = self._resolve(tree, "@DuetData",
                               workspaces=[*tree["workspaces"], WorkspaceRef("DuetData", impostor)])
        assert res.absolute == tree["repos"].parent

    def test_case_mismatch_suggests_the_head(self, tree: dict) -> None:
        (res,) = self._resolve(tree, "@duetdata")
        assert res.error_code == "unknown_head" and "`@DuetData`" in res.error

    def test_unknown_without_a_data_path(self, tree: dict) -> None:
        assert _one(tree, "@DuetData").error_code == "unknown_head"

    def test_not_a_deploy_head(self, tree: dict) -> None:
        folders = {w.name: w.folder for w in tree["workspaces"]}
        assert resolve_at_path("@DuetData/repos", tree["repos"], folders) is None


class TestUserFolder:
    """`@UserData/...` is the person's home folder, for files that belong to no project."""

    @pytest.fixture
    def home(self, tmp_path: Path, monkeypatch) -> Path:
        home = _dir(tmp_path / "home")
        (_dir(home / "Downloads") / "report.pdf").write_bytes(b"")
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
        return home

    def test_bare_head_and_inside(self, tree: dict, home: Path) -> None:
        bare, file = resolve_paths(["@UserData", "@UserData/Downloads/report.pdf"],
                                   tree["repos"], tree["workspaces"])
        assert bare.absolute == home and bare.exists and bare.error is None
        assert file.absolute == home / "Downloads" / "report.pdf" and file.exists and file.base == home

    def test_missing_file_gives_nearest_folder(self, tree: dict, home: Path) -> None:
        res = _one(tree, "@UserData/Downloads/new/notes.md")
        assert not res.exists and res.nearest == ("@UserData/Downloads", home / "Downloads")

    def test_dot_segments_refused(self, tree: dict, home: Path) -> None:
        assert _one(tree, "@UserData/../x").error_code == "dot_segment"

    def test_wins_over_a_workspace_of_the_same_name(self, tree: dict, home: Path, tmp_path: Path) -> None:
        impostor = _dir(tmp_path / "Drive" / "UserData")
        (res,) = resolve_paths(["@UserData"], tree["repos"],
                               [*tree["workspaces"], WorkspaceRef("UserData", impostor)])
        assert res.absolute == home

    def test_case_mismatch_suggests_the_head(self, tree: dict, home: Path) -> None:
        res = _one(tree, "@userdata")
        assert res.error_code == "unknown_head" and "`@UserData`" in res.error

    def test_not_a_deploy_head(self, tree: dict, home: Path) -> None:
        folders = {w.name: w.folder for w in tree["workspaces"]}
        assert resolve_at_path("@UserData/Downloads", tree["repos"], folders) is None

    def test_a_project_reached_through_a_link_keeps_its_address(self, tree: dict, tmp_path: Path,
                                                                 monkeypatch) -> None:
        """`~/Dropbox` is often a link to where the cloud drive really is, also in the home folder."""
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
        (tmp_path / "Drive" / "loose.txt").write_text("x", encoding="utf-8")
        try:
            (tmp_path / "Dropbox").symlink_to(tmp_path / "Drive", target_is_directory=True)
        except OSError:
            pytest.skip("this system doesn't let a test make a symlink")
        asked = ["@UserData/Dropbox/!МетаЛаб/DuetLab/README.md", "@UserData/Dropbox/loose.txt",
                 "@UserData/Dropbox"]
        found = locate_paths(asked, tree["repos"], tree["workspaces"], None, {"DuetLab": "DUE"})
        assert [row["canonical"] for row in found] == [
            "@DuetLab/README.md", "@UserData/Dropbox/loose.txt", "@UserData/Dropbox"]

    def test_a_link_out_of_the_home_folder_is_refused(self, tree: dict, home: Path, tmp_path: Path) -> None:
        try:
            (home / "Elsewhere").symlink_to(tmp_path / "Drive", target_is_directory=True)
        except OSError:
            pytest.skip("this system doesn't let a test make a symlink")
        assert _one(tree, "@UserData/Elsewhere").error_code == "escapes_root"


class TestSameGrammarAsDeploy:
    """Deploy declarations and the tool share `services/at_paths.py`; on every
    address with a repo or workspace head they must give the same answer."""

    ADDRESSES = (
        "@Duet.git", "@Duet.git/spec/PRODUCT.md", "@Duet.git/нет/файла.md",
        "@DuetLab", "@DuetLab/README.md", "@DuetLab/нет.md", "@DuetLab/",
        "@DuetLab//README.md", "@DuetLab\\README.md", "  @DuetLab/README.md ",
        "@МетаЛаб", "@Семейный ЛикБез",
        "@Семейный ЛикБез".replace("й", "и\u0306"),  # NFD
        "@duetlab", "@nope", "@", "@/abs", "DuetLab/README.md", "",
        "@..", "@.", "@DuetLab/..", "@DuetLab/./README.md", "@Duet.git/spec/../spec",
        "@DuetLab\\..\\x",
    )

    def test_same_answer_on_every_address(self, tree: dict) -> None:
        folders = {c.name: str(c.folder) for c in tree["workspaces"]}
        for raw in self.ADDRESSES:
            deploy = resolve_at_path(raw, tree["repos"], folders)
            tool = _one(tree, raw)
            assert deploy == tool.absolute, raw

    def test_tickets_are_only_for_the_tool(self, tree: dict) -> None:
        folders = {c.name: str(c.folder) for c in tree["workspaces"]}
        assert resolve_at_path("@DUE009/INDEX.md", tree["repos"], folders) is None
        assert _one(tree, "@DUE009/INDEX.md").error is None


class TestTool:
    """The MCP tool: text output, a list of paths, empty list refused."""

    def test_empty_list_refused(self) -> None:
        with pytest.raises(McpError):
            resolve_paths_tool([])

    def test_registered_unstructured(self) -> None:
        tools = {t.name: t for t in asyncio.run(mcp.list_tools())}
        assert tools["resolve_paths"].outputSchema is None
        assert list(tools["resolve_paths"].inputSchema["properties"]) == ["paths"]


class TestThroughOrientationService:
    """End to end: scanned workspaces in the DB feed the resolver."""

    def test_scanned_workspace_and_ticket(
        self, tmp_path: Path, db, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from duet.core.scanner import Scanner
        from duet.core.services.orientation import OrientationService
        from tests.fixtures import DuetDataBuilder, ManifestBuilder

        builder = DuetDataBuilder(tmp_path)
        builder.add_root_workspace("Root", folder_name="!Root")
        builder.add_repo("Duet")
        builder.build(monkeypatch)

        lab = builder.get_root_workspace_path(0) / "DuetLab"
        ManifestBuilder.workspace(lab, "DuetLab", ticket_code="DUE")
        _dir(lab / "archive" / "202609" / "DUE002_DuetChat")
        Scanner(db, repos_path=builder.get_repos_path()).scan()

        results = OrientationService(db).resolve_paths(
            ["@Root", "@DUE002/INDEX.md", "@Duet.git", "@DuetData/repos"])

        assert results[0].absolute == builder.get_root_workspace_path(0).resolve()
        assert results[1].absolute == (lab / "archive/202609/DUE002_DuetChat/INDEX.md").resolve()
        assert results[1].ticket.state == "closed" and not results[1].exists
        assert results[2].absolute == builder.get_repo_path("Duet").resolve()
        assert results[3].absolute == builder.duet_data_path / "repos" and results[3].exists


class TestRootBehindSymlink:
    """A root configured through a symlink keeps that form in every answer.

    On macOS the cloud folder is reached as `~/Google Drive`, a symlink to the
    real mount. Resolving it would hand agents the real path instead of the one
    the user configured. Symlinks are resolved only to check containment.
    """

    @pytest.fixture
    def linked(self, tmp_path: Path) -> dict:
        real = _dir(tmp_path / "real")
        lab = real / "DuetLab"
        _manifest(lab, "DuetLab", ticket_code="DUE")
        _dir(lab / "work" / "DUE009_AlphaPaths")
        outside = _dir(tmp_path / "outside")
        (lab / "escape").symlink_to(outside, target_is_directory=True)
        (lab / "inner").symlink_to(lab / "work", target_is_directory=True)

        link = tmp_path / "link"
        link.symlink_to(real, target_is_directory=True)
        return {"lab": link / "DuetLab", "workspaces": [WorkspaceRef("DuetLab", link / "DuetLab")]}

    def _resolve(self, linked: dict, *paths: str):
        return resolve_paths(list(paths), None, linked["workspaces"])

    def test_workspace_and_file_keep_the_symlink(self, linked: dict) -> None:
        lab = linked["lab"]
        workspace, index = self._resolve(linked, "@DuetLab", "@DuetLab/INDEX.md")
        assert workspace.absolute == lab
        assert index.absolute == lab / "INDEX.md" and index.exists

    def test_missing_file_and_nearest_keep_the_symlink(self, linked: dict) -> None:
        lab = linked["lab"]
        (res,) = self._resolve(linked, "@DuetLab/work/new/file.md")
        assert res.absolute == lab / "work" / "new" / "file.md" and not res.exists
        assert res.nearest == ("@DuetLab/work", lab / "work")

    def test_ticket_keeps_the_symlink(self, linked: dict) -> None:
        lab = linked["lab"]
        folder, inside = self._resolve(linked, "@DUE009", "@DUE009/INDEX.md")
        assert folder.absolute == lab / "work" / "DUE009_AlphaPaths"
        assert inside.absolute == lab / "work" / "DUE009_AlphaPaths" / "INDEX.md"

    def test_symlink_inside_the_root_stays_unresolved(self, linked: dict) -> None:
        (res,) = self._resolve(linked, "@DuetLab/inner/DUE009_AlphaPaths")
        assert res.absolute == linked["lab"] / "inner" / "DUE009_AlphaPaths" and res.exists

    def test_symlink_out_of_the_root_is_still_refused(self, linked: dict) -> None:
        (res,) = self._resolve(linked, "@DuetLab/escape/x")
        assert res.error_code == "escapes_root"

    def test_deploy_resolution_agrees(self, linked: dict) -> None:
        folders = {"DuetLab": str(linked["lab"])}
        assert resolve_at_path("@DuetLab/INDEX.md", None, folders) == linked["lab"] / "INDEX.md"
        assert resolve_at_path("@DuetLab/escape/x", None, folders) is None

    def test_root_configured_through_a_symlink(
        self, tmp_path: Path, db, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Scanner, registry and resolver keep the configured symlink end to end."""
        import duet.core.scanner as scanner_module
        import duet.core.services.orientation as workspace_module
        from duet.core.scanner import Scanner
        from duet.core.services.orientation import OrientationService
        from tests.fixtures import DuetDataBuilder, ManifestBuilder

        builder = DuetDataBuilder(tmp_path)
        builder.add_root_workspace("Root", folder_name="!Root")
        builder.build(monkeypatch)
        real_root = builder.get_root_workspace_path(0)
        lab = real_root / "DuetLab"
        ManifestBuilder.workspace(lab, "DuetLab", ticket_code="DUE")
        _dir(lab / "work" / "DUE002_DuetChat")

        link = tmp_path / "linked"
        link.symlink_to(real_root.parent, target_is_directory=True)
        linked_root = link / real_root.name
        for module in (scanner_module, workspace_module):
            monkeypatch.setattr(module, "get_root_workspace_folders", lambda: [str(linked_root)])
        Scanner(db, repos_path=builder.get_repos_path()).scan()

        workspace, ticket = OrientationService(db).resolve_paths(["@DuetLab", "@DUE002/INDEX.md"])

        assert workspace.absolute == linked_root / "DuetLab"
        assert ticket.absolute == linked_root / "DuetLab" / "work" / "DUE002_DuetChat" / "INDEX.md"


class TestUnavailableRoot:
    """A registered workspace folder that is gone refuses its own addresses only."""

    def test_missing_workspace_folder_does_not_stop_the_call(self, tmp_path: Path) -> None:
        present = _dir(tmp_path / "Present")
        workspaces = [WorkspaceRef("Gone", tmp_path / "Gone"), WorkspaceRef("Present", present)]

        bare, inside, other = resolve_paths(["@Gone", "@Gone/INDEX.md", "@Present"], None, workspaces)

        assert bare.error_code == "root_unavailable" and bare.absolute is None
        assert inside.error_code == "root_unavailable"
        assert other.absolute == present and other.exists
        assert "Error:" in render_markdown([bare])

    def test_ambiguous_project_name_and_ticket_number_is_reported(self, tmp_path: Path) -> None:
        owner = _dir(tmp_path / "DuetLab")
        _manifest(owner, "DuetLab", ticket_code="DUE")
        _dir(owner / "work" / "DUE122_Task")
        colliding = _dir(tmp_path / "DUE122")
        _manifest(colliding, "DUE122")
        workspaces = [WorkspaceRef("DuetLab", owner), WorkspaceRef("DUE122", colliding)]

        (res,) = resolve_paths(["@DUE122/INDEX.md"], None, workspaces)
        assert res.error_code == "ambiguous_head"
        assert "@DUE122" in res.error and "DuetLab" in res.error

    def test_unreadable_ticket_shelf_reports_shelf_unavailable(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import os as _os

        owner = _dir(tmp_path / "DuetLab")
        _manifest(owner, "DuetLab", ticket_code="DUE")
        work = _dir(owner / "work")
        workspaces = [WorkspaceRef("DuetLab", owner)]
        real_scandir = _os.scandir

        def blocked_scandir(top):
            if Path(top) == work:
                raise PermissionError(13, "Permission denied", str(work))
            return real_scandir(top)

        monkeypatch.setattr(_os, "scandir", blocked_scandir)
        (res,) = resolve_paths(["@DUE009/INDEX.md"], None, workspaces)
        assert res.error_code == "shelf_unavailable"
        assert "could not read the ticket folders of DuetLab" in res.error
