"""The navigator's service: the board, ticket codes, and the three ways to a focus ticket."""

from __future__ import annotations

import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date
from pathlib import Path

import pytest
import yaml

import services.navigator as navigator
import services.tickets.branches as branches
import services.tickets.writes as writes
from db import DatabaseManager
from services.entities import EntitiesService
from services.orientation import OrientationService
from services.tickets import run
from services.tickets.model import TicketEnv, TicketError

from tests.fixtures import DuetDataBuilder, ManifestBuilder, mode_here

TODAY = date(2026, 12, 18)
posix_permissions = pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs a user whom permissions stop")


def break_manifest(folder: Path) -> None:
    (folder / "context.json").write_text("{", encoding="utf-8")


class Crash(BaseException):
    """The process dies here: nothing after this point runs, cleanup included."""


def slow(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    """Make a step of the navigator slow, so that calls without a common lock overlap."""
    real = getattr(navigator, name)

    def late(*args, **kwargs):
        time.sleep(0.2)
        return real(*args, **kwargs)

    monkeypatch.setattr(navigator, name, late)


class Studio:
    """Cyber (no code) > Lab (DUE) > desks Shell, Meta and agent Bot; Cyber > Concept > Onto (no code)."""

    def __init__(self, tmp_path: Path, db: DatabaseManager, monkeypatch: pytest.MonkeyPatch):
        builder = DuetDataBuilder(tmp_path)
        builder.add_root_workspace("Cyber")
        builder.build(monkeypatch)
        self.root = builder.get_root_workspace_path(0)
        self.lab = self.root / "Lab"
        self.shell = self.lab / "Shell"
        self.concept = self.root / "Concept"
        self.onto = self.concept / "Onto"
        ManifestBuilder.workspace(self.lab, "Lab", ticket_code="DUE")
        ManifestBuilder.workspace(self.shell, "Shell", ticket_code="inherit")
        ManifestBuilder.workspace(self.lab / "Meta", "Meta", ticket_code="inherit")
        ManifestBuilder.workspace(self.lab / "Bot", "Bot", ticket_code="inherit",
                                  workspace_type="agent",
                                  agent={"name": "Bot", "workspace": "@Bot"})
        ManifestBuilder.workspace(self.concept, "Concept")
        ManifestBuilder.workspace(self.onto, "Onto")
        self.db = db
        self.entities = EntitiesService(db)
        self.entities.run_scan()

    @property
    def env(self) -> TicketEnv:
        return TicketEnv(OrientationService(self.db)._workspace_refs(), TODAY,
                         scanned_codes={w.name: w.ticket_code for w in self.db.get_workspaces()})

    def assign(self, workspace: str, **how) -> dict:
        return navigator.assign_code(lambda: self.env, self.entities, workspace, **how)

    def ticket(self, folder: str, *fields: str) -> Path:
        path = self.lab / folder
        path.mkdir(parents=True)
        kind = {"A": "routine", "X": "program"}.get(path.name[3], "project")
        lines = ["---", "folder-type: ticket", f"ticket-type: {kind}", *fields, "---", "", "# T", ""]
        (path / "INDEX.md").write_text("\n".join(lines), encoding="utf-8")
        return path

    def files(self) -> dict[str, bytes]:
        return {str(p.relative_to(self.root)): p.read_bytes()
                for p in self.root.rglob("*") if p.is_file()}


@pytest.fixture
def studio(tmp_path: Path, db: DatabaseManager, monkeypatch: pytest.MonkeyPatch) -> Studio:
    return Studio(tmp_path, db, monkeypatch)


CURATOR = "routine-type: workspace-curation"


def for_desk(*names: str) -> str:
    listed = ", ".join(f'"@{n}"' for n in names)  # Python 3.10 can't nest the quotes.
    return f"additional-workspaces: [{listed}]"


class TestBoard:
    def test_the_owners_open_tickets_in_order(self, studio: Studio) -> None:
        studio.ticket("backlog/DUE001_Later", 'icon: "🌱"', "parent: DUEX01")
        studio.ticket("work/DUE003_Now", "description: Doing it")
        studio.ticket("work/DUEX01_Big")
        studio.ticket("archive/202611/DUE002_Done")
        before = studio.files()

        seen = navigator.board(studio.env, "Lab")

        assert seen["owner"] == {"name": "Lab", "folder": str(studio.lab)}
        assert (seen["workspace"], seen["code"], seen["actions"]) == ("Lab", "DUE", ["new", "home"])
        assert [(t["number"], t["shelf"]) for t in seen["tickets"]] == [
            ("DUE003", "work"), ("DUEX01", "work"), ("DUE001", "backlog")]
        now, big, later = seen["tickets"]
        assert (now["description"], now["ticket_type"], now["error"]) == ("Doing it", "project", None)
        assert big["ticket_type"] == "program"
        assert (later["icon"], later["parent"]) == ("🌱", "DUEX01")
        assert studio.files() == before

    def test_a_desk_shows_its_owners_tickets(self, studio: Studio) -> None:
        studio.ticket("work/DUE003_Now")
        seen = navigator.board(studio.env, "Shell")
        assert seen["owner"]["name"] == "Lab" and seen["workspace"] == "Shell"
        assert [t["number"] for t in seen["tickets"]] == ["DUE003"]
        assert seen["actions"] == ["new", "home"]
        assert navigator.board(studio.env, "Bot")["actions"] == ["new"]

    def test_without_a_code_it_offers_to_assign_one(self, studio: Studio) -> None:
        seen = navigator.board(studio.env, "Onto")
        assert (seen["owner"], seen["code"], seen["tickets"]) == (None, None, [])
        assert (seen["actions"], seen["inherit_from"]) == (["own"], None)

        ManifestBuilder.workspace(studio.concept, "Concept", ticket_code="CNL")
        seen = navigator.board(studio.env, "Onto")
        assert seen["actions"] == ["own", "inherit"]
        assert seen["inherit_from"] == {"name": "Concept", "folder": str(studio.concept),
                                        "code": "CNL"}

    @pytest.mark.parametrize("value", ["YES", "due", "", "ABCD"])
    def test_a_bad_code_is_not_a_missing_one(self, studio: Studio, value: str) -> None:
        ManifestBuilder.workspace(studio.concept, "Concept", ticket_code=value)
        with pytest.raises(TicketError, match="fix or remove that line"):
            navigator.board(studio.env, "Concept")

    def test_unreadable_declarations_are_an_error(self, studio: Studio) -> None:
        (studio.concept / "context.json").write_text("{", encoding="utf-8")
        with pytest.raises(TicketError, match="Invalid JSON"):
            navigator.board(studio.env, "Concept")


class TestAssignCode:
    @pytest.mark.parametrize("code", ["CNL", "YES", "OFF"])
    def test_one_quoted_line_is_added_and_every_other_byte_stays(
        self, studio: Studio, code: str
    ) -> None:
        index = studio.concept / "INDEX.md"
        head = '\ufeff--- \r\nname: "Concept"  # имя\r\ndescription: |\r\n  Смысл\r\n  и образ\r\n'
        rest = "---\r\n\r\n# Концепт\nсмешанные строки\r\nticket-code: в тексте\u2028конец"
        index.write_bytes((head + rest).encode())
        index.chmod(0o640)

        seen = studio.assign("Concept", own=code)

        assert index.read_bytes() == (head + f'ticket-code: "{code}"\r\n' + rest).encode()
        assert index.stat().st_mode & 0o777 == mode_here(0o640)
        assert (seen["code"], seen["scan_error"]) == (code, None)
        assert seen["actions"] == ["new", "home"]
        assert studio.db.find_by_name("Concept").ticket_code == code
        assert [p.name for p in studio.concept.iterdir() if "tmp" in p.name] == []

    def test_a_new_desk_uses_the_owners_numbers(self, studio: Studio) -> None:
        studio.assign("Concept", own="CNL")
        seen = studio.assign("Onto", inherit="Concept")
        assert (seen["owner"]["name"], seen["code"]) == ("Concept", "CNL")
        assert 'ticket-code: "inherit"\n' in (studio.onto / "INDEX.md").read_text(encoding="utf-8")
        created = navigator.create(studio.env, "Onto", "First words")
        assert created["number"] == "CNL001" and created["additional_workspaces"] == ["@Onto"]

    @pytest.mark.parametrize("how, reason", [
        ({"own": "DUE"}, "taken by Lab"),
        ({"own": "due"}, "three uppercase"),
        ({"own": "DU1"}, "three uppercase"),
        ({"own": "inherit"}, "three uppercase"),
        ({"own": "CON"}, "Windows"), ({"own": "PRN"}, "Windows"),
        ({"own": "AUX"}, "Windows"), ({"own": "NUL"}, "Windows"),
        ({"inherit": "Lab"}, "no workspace above"),
        ({"inherit": "Nobody"}, "no workspace above"),
        ({}, "either"), ({"own": "CNL", "inherit": "Lab"}, "either"),
    ])
    def test_refusals_write_nothing(self, studio: Studio, how: dict, reason: str) -> None:
        before = studio.files()
        with pytest.raises(TicketError, match=reason):
            studio.assign("Concept", **how)
        assert studio.files() == before

    @pytest.mark.parametrize("workspace, how", [
        ("Lab", {"own": "NEW"}), ("Shell", {"own": "NEW"}), ("Own", {"inherit": "Lab"})])
    def test_a_code_is_never_changed(self, studio: Studio, workspace: str, how: dict) -> None:
        ManifestBuilder.workspace(studio.lab / "Own", "Own", ticket_code="OWN")
        studio.entities.run_scan(force=True)
        before = studio.files()
        with pytest.raises(TicketError, match=f"{workspace} already has"):
            studio.assign(workspace, **how)
        assert studio.files() == before

    @pytest.mark.parametrize("header", [
        "---\nname: Concept\n",                              # Not closed.
        "---\nname: Concept\nname: Concept\n---\n",          # A repeated key.
        "---\nname: Concept\nicon: [\n---\n",                # Not YAML.
        "---\n{name: Concept}\n---\n",                       # A line can't be added to it.
        "---\nname: Concept\nticket-code:\n---\n",           # The field is there, empty.
        "---\nname: Concept\nticket-code: YES\n---\n",       # A boolean, not a code.
        "# Concept\n",                                       # No frontmatter at all.
    ])
    def test_a_damaged_header_is_left_alone(self, studio: Studio, header: str) -> None:
        index = studio.concept / "INDEX.md"
        index.write_text(header, encoding="utf-8")
        with pytest.raises(TicketError):
            studio.assign("Concept", own="CNL")
        assert index.read_text(encoding="utf-8") == header

    def test_the_owner_named_must_still_be_the_nearest(self, studio: Studio) -> None:
        studio.assign("Cyber", own="CYB")
        shown = navigator.board(studio.env, "Onto")["inherit_from"]["name"]
        assert shown == "Cyber"
        studio.assign("Concept", own="CNL")  # Another window, after the board was shown.
        before = studio.files()
        with pytest.raises(TicketError, match=r"tickets of Concept \(CNL\), not of Cyber"):
            studio.assign("Onto", inherit=shown)
        assert studio.files() == before

    def test_an_unreadable_workspace_in_between_may_be_the_nearest(self, studio: Studio) -> None:
        studio.assign("Cyber", own="CYB")
        (studio.concept / "INDEX.md").write_bytes(b"---\nname: \xff\n---\n")
        with pytest.raises(TicketError, match="Concept"):
            studio.assign("Onto", inherit="Cyber")

    def test_desks_are_not_taken_from_their_owner(self, studio: Studio) -> None:
        studio.assign("Cyber", own="CYB")
        studio.assign("Onto", inherit="Cyber")
        before = studio.files()
        with pytest.raises(TicketError, match=r"Onto \(tickets of Cyber\)"):
            studio.assign("Concept", own="CNL")
        assert studio.files() == before

    def test_a_desk_without_an_owner_gets_one(self, studio: Studio) -> None:
        ManifestBuilder.workspace(studio.onto, "Onto", ticket_code="inherit")
        studio.assign("Concept", own="CNL")
        assert navigator.board(studio.env, "Onto")["owner"]["name"] == "Concept"

    def test_a_code_the_registry_has_not_seen_is_taken(self, studio: Studio) -> None:
        # Its broken manifest keeps Hidden out of the registry, yet the code is written there.
        hidden = studio.root / "Plain" / "Hidden"
        ManifestBuilder.workspace(hidden, "Hidden", ticket_code="HID")
        (hidden / "context.json").write_text("{", encoding="utf-8")
        with pytest.raises(TicketError, match="taken by Hidden"):
            studio.assign("Concept", own="HID")

    def test_an_unavailable_root_is_a_refusal(
        self, studio: Studio, tmp_path: Path, monkeypatch
    ) -> None:
        gone = tmp_path / "Unmounted"
        monkeypatch.setattr("scanner.get_root_workspace_folders",
                            lambda: [str(studio.root), str(gone)])
        before = studio.files()
        with pytest.raises(TicketError, match="Unmounted"):
            studio.assign("Concept", own="CNL")
        assert studio.files() == before

    def test_a_header_that_may_hide_the_code_is_a_refusal(self, studio: Studio) -> None:
        (studio.shell / "INDEX.md").write_text("---\nname: Shell\nticket-code: CNL\n", encoding="utf-8")
        with pytest.raises(TicketError, match="Shell.*not closed"):
            studio.assign("Concept", own="CNL")

    @posix_permissions
    def test_an_unreadable_folder_is_a_refusal(self, studio: Studio) -> None:
        closed = studio.lab / "Closed"
        closed.mkdir()
        closed.chmod(0o000)
        try:
            with pytest.raises(TicketError, match="Closed"):
                studio.assign("Concept", own="CNL")
        finally:
            closed.chmod(0o755)
        assert studio.assign("Concept", own="CNL")["scan_error"] is None

    def test_a_workspace_on_a_shelf_is_invisible_before_and_after(self, studio: Studio) -> None:
        ManifestBuilder.workspace(studio.concept / "work" / "Inner", "Inner")
        studio.entities.run_scan(force=True)
        before = sorted(e.name for e in studio.db.get_workspaces())
        studio.assign("Concept", own="CNL")
        assert sorted(e.name for e in studio.db.get_workspaces()) == before
        assert "Inner" not in before

    def test_one_code_for_two_workspaces_at_once(self, studio: Studio, monkeypatch) -> None:
        slow(monkeypatch, "write_index")
        env, gate = studio.env, threading.Barrier(2)

        def assign(name: str) -> str:
            gate.wait()
            try:
                navigator.assign_code(lambda: env, studio.entities, name, own="NEW")
                return "written"
            except TicketError as error:
                return str(error)

        with ThreadPoolExecutor(2) as pool:
            answers = sorted(pool.map(assign, ["Concept", "Cyber"]))
        assert answers[1] == "written" and "taken by" in answers[0]

    def test_a_manifest_in_another_case_is_seen_as_the_scan_sees_it(self, studio: Studio) -> None:
        # On a drive that ignores case, `Context.json` is a manifest; elsewhere it is not.
        hidden = studio.root / "Hidden"
        ManifestBuilder.workspace(hidden, "Hidden", ticket_code="HID")
        (hidden / "context.json").rename(hidden / "Context.json")
        studio.entities.run_scan(force=True)
        if studio.db.find_by_name("Hidden") is None:
            assert studio.assign("Concept", own="HID")["scan_error"] is None
            return
        before = studio.files()
        with pytest.raises(TicketError, match="taken by Hidden"):
            studio.assign("Concept", own="HID")
        assert studio.files() == before

    def test_a_header_with_bare_cr_holds_its_code(self, studio: Studio) -> None:
        hidden = studio.root / "Hidden"
        ManifestBuilder.workspace(hidden, "Hidden", ticket_code="HID")
        index = hidden / "INDEX.md"
        index.write_bytes(index.read_bytes().replace(b"\n", b"\r"))
        studio.entities.run_scan(force=True)
        assert studio.db.find_by_name("Hidden").ticket_code == "HID"
        with pytest.raises(TicketError, match="taken by Hidden"):
            studio.assign("Concept", own="HID")

    def test_a_header_that_can_be_read_but_not_edited_is_refused(self, studio: Studio) -> None:
        index = studio.concept / "INDEX.md"
        index.write_bytes(index.read_bytes().replace(b"\n", b"\r"))
        before = studio.files()
        assert navigator.board(studio.env, "Concept")["actions"] == ["own"]
        with pytest.raises(TicketError, match="line endings"):
            studio.assign("Concept", own="CNL")
        assert studio.files() == before

    def _cyber_with_a_desk_below_concept(self, studio: Studio) -> Path:
        """Cyber (CYB) > Concept > Temp (TMP) > Other, a desk. Returns Temp's folder."""
        ManifestBuilder.workspace(studio.root, "Cyber", ticket_code="CYB")
        temp = studio.concept / "Temp"
        ManifestBuilder.workspace(temp, "Temp", ticket_code="TMP")
        ManifestBuilder.workspace(temp / "Other", "Other", ticket_code="inherit")
        return temp

    def test_a_broken_workspace_is_not_the_owner_of_a_desk(self, studio: Studio) -> None:
        break_manifest(self._cyber_with_a_desk_below_concept(studio))
        studio.entities.run_scan(force=True)
        seen = navigator.board(studio.env, "Other")
        assert seen["owner"]["name"] == "Cyber" and seen["actions"] == []
        assert "Temp" in seen["scan_error"], "it may be the nearest owner once it is repaired"
        before = studio.files()
        for write in (lambda: navigator.create(studio.env, "Other", "Idea"),
                      lambda: navigator.open_home(studio.env, "Other")):
            with pytest.raises(TicketError, match="Temp"):
                write()
        with pytest.raises(TicketError, match=r"Other \(tickets of Cyber\)"):
            studio.assign("Concept", own="CNL")
        assert studio.files() == before

    def test_with_the_manifest_repaired_the_same_desk_is_not_in_the_way(
        self, studio: Studio
    ) -> None:
        self._cyber_with_a_desk_below_concept(studio)
        studio.entities.run_scan(force=True)
        assert studio.assign("Concept", own="CNL")["scan_error"] is None
        assert navigator.board(studio.env, "Other")["owner"]["name"] == "Temp"

    def test_a_desk_that_is_broken_now_is_not_taken_over_either(self, studio: Studio) -> None:
        ManifestBuilder.workspace(studio.root, "Cyber", ticket_code="CYB")
        ManifestBuilder.workspace(studio.onto, "Onto", ticket_code="inherit")
        break_manifest(studio.onto)
        studio.entities.run_scan(force=True)
        before = studio.files()
        with pytest.raises(TicketError, match=r"once every context.json can be read: Onto"):
            studio.assign("Concept", own="CNL")
        assert studio.files() == before

    def test_a_nearer_owner_the_scan_has_not_seen_yet(self, studio: Studio) -> None:
        studio.assign("Cyber", own="CYB")
        between = studio.onto / "Between"
        ManifestBuilder.workspace(between / "Deep", "Deep")
        studio.entities.run_scan(force=True)
        assert navigator.board(studio.env, "Deep")["inherit_from"]["name"] == "Cyber"
        ManifestBuilder.workspace(between, "Between", ticket_code="BTW")  # No scan after this.
        before = studio.files()
        with pytest.raises(TicketError, match=r"tickets of Between \(BTW\), not of Cyber"):
            studio.assign("Deep", inherit="Cyber")
        assert studio.files() == before

        offered = navigator.board(studio.env, "Deep")["inherit_from"]
        assert offered == {"name": "Between", "folder": str(between), "code": "BTW"}
        seen = studio.assign("Deep", inherit="Between")
        assert (seen["owner"]["name"], seen["scan_error"]) == ("Between", None)

    def test_the_answer_comes_from_the_registry_after_the_scan(
        self, studio: Studio, monkeypatch
    ) -> None:
        studio.assign("Cyber", own="CYB")
        between = studio.onto / "Between"
        ManifestBuilder.workspace(between / "Deep", "Deep")
        studio.entities.run_scan(force=True)
        real = studio.entities.run_scan

        def scan(force: bool = False) -> dict:
            # Someone makes Between a workspace after the check and before the scan.
            ManifestBuilder.workspace(between, "Between", ticket_code="BTW")
            return real(force=force)

        monkeypatch.setattr(studio.entities, "run_scan", scan)
        assert studio.assign("Deep", inherit="Cyber")["owner"]["name"] == "Between"

    def test_an_uncertain_chain_is_a_refusal(self, studio: Studio) -> None:
        studio.assign("Cyber", own="CYB")
        break_manifest(studio.concept)
        before = studio.files()
        with pytest.raises(TicketError, match="Concept"):
            studio.assign("Onto", inherit="Cyber")
        assert studio.files() == before

    @pytest.mark.parametrize("how", [{"own": "XYZ"}, {"inherit": "Cyber"}])
    @pytest.mark.parametrize("change, reason", [
        (lambda folder: ManifestBuilder.workspace(folder, "OtherBusiness"), "named OtherBusiness"),
        (break_manifest, "Invalid JSON"),
        (lambda folder: (folder / "context.json").unlink(), "no context.json"),
    ])
    def test_only_the_chosen_workspace_gets_the_code(
        self, studio: Studio, how: dict, change, reason: str
    ) -> None:
        studio.assign("Cyber", own="CYB")
        change(studio.concept)
        before = studio.files()
        with pytest.raises(TicketError, match=reason):
            studio.assign("Concept", **how)
        assert studio.files() == before

    def test_the_manifest_is_checked_again_right_before_the_write(
        self, studio: Studio, monkeypatch
    ) -> None:
        real = navigator._check_own_code

        def check(ref, code) -> None:
            real(ref, code)
            break_manifest(studio.concept)

        monkeypatch.setattr(navigator, "_check_own_code", check)
        with pytest.raises(TicketError, match="Invalid JSON"):
            studio.assign("Concept", own="XYZ")
        assert "ticket-code" not in (studio.concept / "INDEX.md").read_text(encoding="utf-8")

    def test_a_broken_root_would_hide_the_workspace(self, studio: Studio) -> None:
        break_manifest(studio.root)
        before = studio.files()
        with pytest.raises(TicketError, match="Cyber"):
            studio.assign("Concept", own="XYZ")
        assert studio.files() == before

    def test_an_edit_saved_during_the_check_is_kept(self, studio: Studio, monkeypatch) -> None:
        index = studio.concept / "INDEX.md"
        real = navigator.find_workspace_folders

        def walk() -> list[Path]:
            with index.open("a", encoding="utf-8") as file:
                file.write("Saved by the person.\n")
            return real()

        monkeypatch.setattr(navigator, "find_workspace_folders", walk)
        with pytest.raises(TicketError, match="changed while it was being checked"):
            studio.assign("Concept", own="CNL")
        text = index.read_text(encoding="utf-8")
        assert text.endswith("Saved by the person.\n") and "ticket-code" not in text

    def test_a_failed_write_changes_nothing(self, studio: Studio, monkeypatch) -> None:
        before = studio.files()

        def refuse(source, target) -> None:
            raise OSError("disk unavailable")

        monkeypatch.setattr(writes.os, "replace", refuse)
        with pytest.raises(TicketError, match="Nothing was changed"):
            studio.assign("Concept", own="CNL")
        assert studio.files() == before

    def test_a_failed_scan_is_told_and_the_repeat_only_scans(
        self, studio: Studio, monkeypatch
    ) -> None:
        index = studio.concept / "INDEX.md"
        with monkeypatch.context() as patch:
            def fail(self) -> dict:
                raise OSError("drive stalled")

            patch.setattr("services.entities.Scanner.scan", fail)
            seen = studio.assign("Concept", own="CNL")
        assert (seen["code"], seen["scan_error"]) == ("CNL", "drive stalled")
        assert studio.db.find_by_name("Concept").ticket_code is None

        written = index.stat().st_mtime_ns
        again = studio.assign("Concept", own="CNL")
        assert again["scan_error"] is None
        assert index.stat().st_mtime_ns == written
        assert index.read_text(encoding="utf-8").count("ticket-code") == 1
        assert studio.db.find_by_name("Concept").ticket_code == "CNL"

    def test_a_scan_that_misses_the_workspace_is_not_a_success(
        self, studio: Studio, monkeypatch
    ) -> None:
        def blind(self, force: bool = False) -> dict:
            self.index_frontmatters = {}
            return {"status": "completed", "entities_count": 0, "errors": []}

        monkeypatch.setattr(EntitiesService, "run_scan", blind)
        assert "without finding" in studio.assign("Concept", own="CNL")["scan_error"]


@pytest.mark.parametrize("call", [
    lambda s: navigator.board(s.env, 5),
    lambda s: s.assign(None, own="CNL"),
    lambda s: s.assign("Concept", own=["CNL"]),
    lambda s: s.assign("Concept", inherit=True),
    lambda s: navigator.take(s.env, 102),
    lambda s: navigator.create(s.env, "Lab", None),
    lambda s: navigator.open_home(s.env, {}),
])
def test_a_wrong_type_is_a_refusal(studio: Studio, call) -> None:
    before = studio.files()
    with pytest.raises(TicketError, match="must be a string"):
        call(studio)
    assert studio.files() == before


class TestChosenOwner:
    """A ticket goes to the business the person sees, or nowhere."""

    WRITES = [lambda env, name: navigator.create(env, name, "Idea"), navigator.open_home]

    def refused(self, studio: Studio, workspace: str, reason: str) -> None:
        before = studio.files()
        for write in self.WRITES:
            with pytest.raises(TicketError, match=reason):
                write(studio.env, workspace)
        assert studio.files() == before

    def test_the_offered_owner_was_replaced(self, studio: Studio) -> None:
        studio.assign("Concept", own="CNL")
        offered = navigator.board(studio.env, "Onto")["inherit_from"]["name"]
        ManifestBuilder.workspace(studio.concept, "OtherBusiness", ticket_code="AAA")
        before = studio.files()
        with pytest.raises(TicketError, match=r"tickets of OtherBusiness \(AAA\), not of Concept"):
            studio.assign("Onto", inherit=offered)
        assert studio.files() == before

    @pytest.mark.parametrize("line", ['ticket-code: "CNL"', "name: Concept"])
    def test_an_ambiguous_header_on_the_way(self, studio: Studio, line: str) -> None:
        studio.assign("Concept", own="CNL")
        ManifestBuilder.workspace(studio.onto / "Deep", "Deep", ticket_code="inherit")
        studio.entities.run_scan(force=True)
        index = studio.concept / "INDEX.md"
        index.write_text(index.read_text(encoding="utf-8").replace("---\n", f"---\n{line}\n", 1),
                         encoding="utf-8")
        before = studio.files()
        with pytest.raises(TicketError, match="more than once"):
            studio.assign("Onto", inherit="Concept")
        assert studio.files() == before
        self.refused(studio, "Deep", "more than once")

    def test_a_wrong_code_on_the_way(self, studio: Studio) -> None:
        studio.assign("Cyber", own="CYB")
        studio.assign("Onto", inherit="Cyber")
        ManifestBuilder.workspace(studio.concept, "Concept", ticket_code="YES")
        self.refused(studio, "Onto", "fix or remove that line")

    @pytest.mark.parametrize("make", [lambda env: navigator.create(env, "Shell", "Idea"),
                                      lambda env: navigator.open_home(env, "Shell")])
    def test_one_failed_read_does_not_send_a_ticket_to_the_business_above(
            self, studio: Studio, monkeypatch: pytest.MonkeyPatch, make) -> None:
        """Between the check and the write the owner's manifest fails to be read, once."""
        index = studio.root / "INDEX.md"
        index.write_text(index.read_text(encoding="utf-8").replace("---\n", "---\nticket-code: CYB\n", 1), encoding="utf-8")
        studio.entities.run_scan(force=True)
        assert navigator.board(studio.env, "Shell")["owner"]["name"] == "Lab"
        real_create, real_read, failures = navigator.create_ticket, Path.read_text, []

        def create(*args, **kwargs):
            failures.append(studio.lab / "context.json")
            return real_create(*args, **kwargs)

        def read(self, *args, **kwargs):
            if failures and self == failures[0]:
                failures.pop()
                raise OSError("the drive hiccuped")
            return real_read(self, *args, **kwargs)

        monkeypatch.setattr(navigator, "create_ticket", create)
        monkeypatch.setattr(Path, "read_text", read)
        with pytest.raises(TicketError):
            make(studio.env)
        assert not failures, "the read really failed"
        assert not list(studio.root.rglob("work/*/INDEX.md"))
        monkeypatch.undo()

    @pytest.mark.parametrize("workspace", ["Lab", "Shell"])
    def test_the_business_was_replaced(self, studio: Studio, workspace: str) -> None:
        ManifestBuilder.workspace(studio.lab, "OtherBusiness", ticket_code="OTH")
        self.refused(studio, workspace, "OtherBusiness")

    def test_the_business_was_replaced_while_a_branch_was_waited_for(
        self, studio: Studio, monkeypatch
    ) -> None:
        studio.ticket("backlog/DUEA01_Old", CURATOR, "git-branch-name: DUEA01_Old",
                      "git-branch-repos: Duet")
        real, env = navigator.ticket_lock, studio.env

        @contextmanager
        def lock(number: str):
            with real(number):
                ManifestBuilder.workspace(studio.lab, "OtherBusiness", ticket_code="DUE")
                yield

        monkeypatch.setattr(navigator, "ticket_lock", lock)
        with pytest.raises(TicketError, match="named OtherBusiness, not Lab"):
            navigator.open_home(env, "Lab")
        assert (studio.lab / "backlog" / "DUEA01_Old").is_dir()

    def test_the_business_was_replaced_while_its_tickets_were_read(
        self, studio: Studio, monkeypatch
    ) -> None:
        import services.tickets.model as model
        real = model.load_owner

        def read(workspace, code):
            loaded = real(workspace, code)
            ManifestBuilder.workspace(studio.lab, "OtherBusiness", ticket_code="DUE")
            return loaded

        for module in (model, navigator):
            monkeypatch.setattr(module, "load_owner", read, raising=False)
        with pytest.raises(TicketError, match="named OtherBusiness, not Lab"):
            navigator.create(studio.env, "Lab", "Idea")
        assert not (studio.lab / "work").exists()

    def _nearer_owner(self, studio: Studio) -> Path:
        """Cyber (CYB) > Concept > Onto > Between > Deep, where Between gets BTW after the scan."""
        studio.assign("Cyber", own="CYB")
        between = studio.onto / "Between"
        ManifestBuilder.workspace(between / "Deep", "Deep")
        studio.entities.run_scan(force=True)
        ManifestBuilder.workspace(between, "Between", ticket_code="BTW")
        return between

    def test_after_a_failed_scan_the_answer_names_the_chosen_owner(
        self, studio: Studio, monkeypatch
    ) -> None:
        between = self._nearer_owner(studio)
        with monkeypatch.context() as patch:
            def offline(self) -> dict:
                raise OSError("offline")

            patch.setattr("services.entities.Scanner.scan", offline)
            answer = studio.assign("Deep", inherit="Between")
        assert answer["scan_error"] == "offline" and answer["actions"] == []
        assert answer["owner"] == {"name": "Between", "folder": str(between)}
        assert answer["code"] == "BTW"

        # The same after the page is opened again, when that answer is gone.
        again = navigator.board(studio.env, "Deep")
        assert (again["owner"], again["actions"]) == (answer["owner"], [])
        assert "the last scan found Cyber. Run `scan`" in again["scan_error"]
        self.refused(studio, "Deep", r"tickets of Between \(BTW\), but the last scan found Cyber")

        before = studio.files()
        repeated = studio.assign("Deep", inherit=again["owner"]["name"])
        assert studio.files() == before, "the repeat only scans"
        assert (repeated["scan_error"], repeated["actions"]) == (None, ["new", "home"])
        created = navigator.create(studio.env, "Deep", "Idea")
        assert (created["number"], created["owner"]) == ("BTW001", str(between))

    def test_a_nearer_owner_above_a_working_desk(self, studio: Studio) -> None:
        studio.assign("Cyber", own="CYB")
        studio.assign("Onto", inherit="Cyber")
        ManifestBuilder.workspace(studio.concept, "Concept", ticket_code="CNL")
        self.refused(studio, "Onto", "CNL.* of Concept is on disk, but the last scan hasn't read it")
        studio.entities.run_scan(force=True)
        assert navigator.create(studio.env, "Onto", "Idea")["number"] == "CNL001"

    def test_an_own_code_the_scan_has_not_read(self, studio: Studio, monkeypatch) -> None:
        with monkeypatch.context() as patch:
            def offline(self) -> dict:
                raise OSError("offline")

            patch.setattr("services.entities.Scanner.scan", offline)
            answer = studio.assign("Concept", own="CNL")
        assert (answer["owner"]["name"], answer["code"], answer["actions"]) == ("Concept", "CNL", [])
        assert navigator.board(studio.env, "Concept")["actions"] == []
        self.refused(studio, "Concept", "the last scan hasn't read it")
        assert studio.assign("Concept", own="CNL")["actions"] == ["new", "home"]
        assert navigator.create(studio.env, "Concept", "Idea")["number"] == "CNL001"

    def test_the_second_workspace_of_one_name_is_still_itself(self, studio: Studio) -> None:
        twin = studio.root / "Twin"
        ManifestBuilder.workspace(twin, "Lab", ticket_code="TWN")
        studio.entities.run_scan(force=True)
        assert studio.db.find_by_name("Lab (1)") is not None
        assert navigator.create(studio.env, "Lab (1)", "Idea")["owner"] == str(twin)


class TestTake:
    def test_backlog_goes_to_work_and_a_repeat_changes_nothing(self, studio: Studio) -> None:
        studio.ticket("backlog/DUE001_Later")
        taken = navigator.take(studio.env, "@DUE001")
        assert (taken["shelf"], taken["folder"]) == ("work", str(studio.lab / "work/DUE001_Later"))
        after = studio.files()
        assert navigator.take(studio.env, "DUE001") == taken
        assert studio.files() == after

    def test_an_archived_ticket_stays(self, studio: Studio) -> None:
        studio.ticket("archive/202611/DUE001_Done", "closed: 2026-11-02")
        before = studio.files()
        assert navigator.take(studio.env, "DUE001")["shelf"] == "archive"
        assert studio.files() == before

    def test_the_record_is_the_one_ticket_tools_report(self, studio: Studio) -> None:
        studio.ticket("work/DUE001_Now", for_desk("Shell"))
        result = run("tickets", studio.env.workspaces, TODAY, number="DUE001")
        assert navigator.take(studio.env, "DUE001") == result.tickets[0]

    def test_a_shelved_ticket_with_branch_fields_is_taken_too(self, studio: Studio) -> None:
        studio.ticket("backlog/DUE001_Later", "git-branch-name: DUE001_Later",
                      "git-branch-repos: Duet")
        assert navigator.take(studio.env, "DUE001")["shelf"] == "work"

    def test_a_failed_move_is_an_error_and_the_ticket_stays(
        self, studio: Studio, monkeypatch
    ) -> None:
        studio.ticket("backlog/DUE001_Later")
        before = studio.files()

        def refuse(self, target) -> None:
            raise OSError("drive stalled")

        monkeypatch.setattr(Path, "rename", refuse)
        with pytest.raises(TicketError, match="drive stalled"):
            navigator.take(studio.env, "DUE001")
        assert studio.files() == before

    def test_an_unknown_number_is_refused(self, studio: Studio) -> None:
        with pytest.raises(TicketError, match="DUE404 not found"):
            navigator.take(studio.env, "DUE404")


class TestCreate:
    def test_a_business_and_a_desk(self, studio: Studio) -> None:
        own = navigator.create(studio.env, "Lab", "bus tickets")
        assert (own["number"], own["name"], own["shelf"]) == ("DUE001", "BusTickets", "work")
        assert own["additional_workspaces"] is None
        desk = navigator.create(studio.env, "Shell", "Чат")
        assert (desk["number"], desk["owner"]) == ("DUE002", str(studio.lab))
        assert desk["additional_workspaces"] == ["@Shell"]

    def test_no_code_no_ticket(self, studio: Studio) -> None:
        with pytest.raises(TicketError, match="has no tickets"):
            navigator.create(studio.env, "Concept", "Idea")
        assert not (studio.concept / "work").exists()


class TestWholeTicket:
    """A ticket is on its shelf whole or not at all."""

    @pytest.mark.parametrize("step", ["write_index", "rename"])
    def test_a_crash_leaves_no_ticket_and_the_number_is_free(
        self, studio: Studio, monkeypatch, step: str
    ) -> None:
        def die(*args) -> None:
            raise Crash

        with monkeypatch.context() as patch:
            patch.setattr(writes if step == "write_index" else writes.os, step, die)
            with pytest.raises(Crash):
                navigator.create(studio.env, "Lab", "First")
        assert [p.name for p in (studio.lab / "work").iterdir()] == [writes.DRAFT_FOLDER]
        assert navigator.board(studio.env, "Lab")["tickets"] == []

        assert navigator.create(studio.env, "Lab", "Second")["number"] == "DUE001"
        assert [p.name for p in (studio.lab / "work").iterdir()] == ["DUE001_Second"]

    @pytest.mark.parametrize("strange", ["notes.md", "sub/INDEX.md"])
    def test_what_duet_did_not_create_stays(self, studio: Studio, strange: str) -> None:
        draft = studio.lab / "work" / writes.DRAFT_FOLDER
        (draft / strange).parent.mkdir(parents=True)
        (draft / strange).write_text("mine", encoding="utf-8")
        (draft / "INDEX.md").write_text("half a ticket", encoding="utf-8")
        before = studio.files()
        with pytest.raises(TicketError, match=f"{writes.DRAFT_FOLDER}.*{strange[:3]}"):
            navigator.create(studio.env, "Lab", "Idea")
        assert studio.files() == before

    def test_a_failure_does_not_clean_up_a_strangers_file(
        self, studio: Studio, monkeypatch
    ) -> None:
        def refuse(source, target) -> None:
            (Path(source) / "notes.md").write_text("mine", encoding="utf-8")
            raise PermissionError("locked by the sync client")

        monkeypatch.setattr(writes.os, "rename", refuse)
        with pytest.raises(TicketError, match="DUE001 is still free"):
            navigator.create(studio.env, "Lab", "Idea")
        assert (studio.lab / "work" / writes.DRAFT_FOLDER / "notes.md").read_text(encoding="utf-8") == "mine"

    def test_a_half_written_index_is_cleaned_up(self, studio: Studio) -> None:
        draft = studio.lab / "work" / writes.DRAFT_FOLDER
        draft.mkdir(parents=True)
        (draft / "INDEX.md.tmp").write_text("---\nfold", encoding="utf-8")
        assert navigator.create(studio.env, "Lab", "Idea")["number"] == "DUE001"
        assert [p.name for p in (studio.lab / "work").iterdir()] == ["DUE001_Idea"]

    def test_a_taken_place_is_not_overwritten_and_the_next_number_is_used(
        self, studio: Studio, monkeypatch
    ) -> None:
        real = os.rename

        def race(source, target) -> None:
            if Path(target).name == "DUE001_Idea":
                Path(target).mkdir()
                (Path(target) / "notes.md").write_text("theirs", encoding="utf-8")
            real(source, target)

        monkeypatch.setattr(writes.os, "rename", race)
        created = navigator.create(studio.env, "Lab", "Idea")
        assert created["number"] == "DUE002"
        assert "# DUE002 — Idea" in (Path(created["folder"]) / "INDEX.md").read_text(encoding="utf-8")
        assert [p.name for p in (studio.lab / "work/DUE001_Idea").iterdir()] == ["notes.md"]
        assert not (studio.lab / "work" / writes.DRAFT_FOLDER).exists()

    def test_a_file_in_the_place_is_an_error_not_a_loop(self, studio: Studio) -> None:
        (studio.lab / "work").mkdir()
        (studio.lab / "work" / "DUE001_Idea").write_text("a file", encoding="utf-8")
        with pytest.raises(TicketError, match="isn't a ticket folder"):
            navigator.create(studio.env, "Lab", "Idea")
        assert [p.name for p in (studio.lab / "work").iterdir()] == ["DUE001_Idea"]

    def test_a_failed_rename_keeps_the_number(self, studio: Studio, monkeypatch) -> None:
        def refuse(source, target) -> None:
            raise PermissionError("locked by the sync client")

        with monkeypatch.context() as patch:
            patch.setattr(writes.os, "rename", refuse)
            with pytest.raises(TicketError, match="DUE001 is still free"):
                navigator.create(studio.env, "Lab", "Idea")
        assert list((studio.lab / "work").iterdir()) == []


class TestOpenHome:
    def test_the_first_time_creates_and_later_returns(self, studio: Studio) -> None:
        lab = navigator.open_home(studio.env, "Lab")
        shell = navigator.open_home(studio.env, "Shell")
        assert (lab["number"], lab["name"], lab["additional_workspaces"]) == (
            "DUEA01", "LabCuration", None)
        assert (shell["number"], shell["name"], shell["additional_workspaces"]) == (
            "DUEA02", "ShellCuration", ["@Shell"])
        header = (Path(shell["folder"]) / "INDEX.md").read_text(encoding="utf-8").split("---")[1]
        assert yaml.safe_load(header)["routine-type"] == "workspace-curation"
        after = studio.files()
        assert navigator.open_home(studio.env, "Lab") == lab
        assert navigator.open_home(studio.env, "Shell") == shell
        assert studio.files() == after

    def test_work_goes_before_backlog_and_then_the_number(self, studio: Studio) -> None:
        studio.ticket("backlog/DUEA01_Old", CURATOR)
        studio.ticket("work/DUEA02_Desk", CURATOR, for_desk("Shell"))
        studio.ticket("work/DUEA03_Both", CURATOR, for_desk("Shell", "Meta"))
        studio.ticket("work/DUEA04_Other", "routine-type: weekly-review")
        studio.ticket("work/DUEA05_Lab", CURATOR, "additional-workspaces: []")
        studio.ticket("work/DUEA06_Lab", CURATOR)
        assert navigator.open_home(studio.env, "Lab")["number"] == "DUEA05"
        assert navigator.open_home(studio.env, "Shell")["number"] == "DUEA02"
        assert navigator.open_home(studio.env, "Meta")["number"] == "DUEA07"

    def test_from_the_backlog_it_goes_to_work(self, studio: Studio) -> None:
        studio.ticket("backlog/DUEA01_Old", CURATOR)
        opened = navigator.open_home(studio.env, "Lab")
        assert (opened["number"], opened["shelf"]) == ("DUEA01", "work")
        assert (studio.lab / "work" / "DUEA01_Old").is_dir()

    def test_the_choice_and_the_move_are_one_step(self, studio: Studio, monkeypatch) -> None:
        studio.ticket("backlog/DUEA01_Old", CURATOR)
        real, depth, env = navigator.disk_lock, [0], studio.env

        @contextmanager
        def lock():
            depth[0] += 1
            with real():
                yield
            depth[0] -= 1
            if depth[0] == 0 and lock.edit:
                # The first moment anyone else can get the lock.
                lock.edit = False
                edited = run("edit_ticket", env.workspaces, TODAY, ticket="DUEA01",
                             additional_workspaces=["@Shell"])
                assert not edited.is_error, edited.text

        lock.edit = True
        monkeypatch.setattr(navigator, "disk_lock", lock)
        opened = navigator.open_home(env, "Lab")
        assert (opened["number"], opened["additional_workspaces"]) == ("DUEA01", None)
        assert (studio.lab / "work" / "DUEA01_Old").is_dir()

    def test_after_waiting_for_a_branch_the_choice_is_made_again(
        self, studio: Studio, monkeypatch
    ) -> None:
        studio.ticket("backlog/DUEA01_Old", CURATOR, "git-branch-name: DUEA01_Old",
                      "git-branch-repos: Duet")
        studio.ticket("backlog/DUEA02_Next", CURATOR)
        real, env, waited = branches.ticket_lock, studio.env, []

        @contextmanager
        def lock(number: str):
            with real(number):
                if not waited:
                    edited = run("edit_ticket", env.workspaces, TODAY, ticket="DUEA01",
                                 additional_workspaces=["@Shell"])
                    assert not edited.is_error, edited.text
                waited.append(number)
                yield

        monkeypatch.setattr(branches, "ticket_lock", lock)
        monkeypatch.setattr(navigator, "ticket_lock", lock, raising=False)
        assert navigator.open_home(env, "Lab")["number"] == "DUEA02"
        assert waited == ["DUEA01"]
        assert (studio.lab / "backlog" / "DUEA01_Old").is_dir()

    def test_a_curator_with_branch_fields_goes_to_work(self, studio: Studio) -> None:
        studio.ticket("backlog/DUEA01_Old", CURATOR, "git-branch-name: DUEA01_Old",
                      "git-branch-repos: Duet")
        assert navigator.open_home(studio.env, "Lab")["shelf"] == "work"

    def test_only_in_the_archive_is_told(self, studio: Studio) -> None:
        studio.ticket("archive/202611/DUEA01_Old", CURATOR)
        before = studio.files()
        with pytest.raises(TicketError, match="DUEA01 Old, is in the archive"):
            navigator.open_home(studio.env, "Lab")
        assert studio.files() == before
        # The desk has none anywhere, so it gets its own.
        assert navigator.open_home(studio.env, "Shell")["number"] == "DUEA02"

    @pytest.mark.parametrize("shelf", ["work", "backlog", "archive/202611"])
    @pytest.mark.parametrize("content", [
        b"\xff\xfe", b"---\nroutine-type: workspace-curation\n",
        b"---\nroutine-type: workspace-curation\nadditional-workspaces: Shell\n---\n",
        b"---\nroutine-type: a\nroutine-type: workspace-curation\n---\n",
    ])
    def test_an_unreadable_routine_is_not_a_missing_curator(
        self, studio: Studio, shelf: str, content: bytes
    ) -> None:
        (studio.ticket(f"{shelf}/DUEA01_Old") / "INDEX.md").write_bytes(content)
        before = studio.files()
        with pytest.raises(TicketError, match="unknown whether DUEA01 Old is the Curator"):
            navigator.open_home(studio.env, "Lab")
        assert studio.files() == before

    @pytest.mark.parametrize("damaged", ["work/DUEA02_Other", "backlog/DUEA02_Other"])
    @pytest.mark.parametrize("content", [
        b"\xff\xfe", b"---\nroutine-type: workspace-curation\nadditional-workspaces: Shell\n---\n",
    ])
    def test_a_damaged_routine_is_an_error_even_beside_a_healthy_curator(
        self, studio: Studio, damaged: str, content: bytes
    ) -> None:
        studio.ticket("work/DUEA01_Lab", CURATOR)
        (studio.ticket(damaged) / "INDEX.md").write_bytes(content)
        before = studio.files()
        with pytest.raises(TicketError, match="unknown whether DUEA02 Other is the Curator"):
            navigator.open_home(studio.env, "Lab")
        assert studio.files() == before

    def test_the_class_is_matched_in_any_case(self, studio: Studio) -> None:
        studio.ticket("work/DUEA01_Lab", "routine-type: Workspace-Curation")
        assert navigator.open_home(studio.env, "Lab")["number"] == "DUEA01"

    def test_a_routine_folder_without_an_index_is_not_a_curator(self, studio: Studio) -> None:
        (studio.lab / "work" / "DUEA01_Bare").mkdir(parents=True)
        assert navigator.open_home(studio.env, "Lab")["number"] == "DUEA02"
        assert navigator.open_home(studio.env, "Lab")["number"] == "DUEA02"

    def test_an_agents_desk_is_refused(self, studio: Studio) -> None:
        with pytest.raises(TicketError, match="Agent installations"):
            navigator.open_home(studio.env, "Bot")
        assert not (studio.lab / "work").exists()

    def test_a_long_workspace_name(self, studio: Studio) -> None:
        ManifestBuilder.workspace(studio.lab / "Long", "Дом и большой сад", ticket_code="inherit")
        studio.entities.run_scan(force=True)
        opened = navigator.open_home(studio.env, "Дом и большой сад")
        assert opened["name"] == "ДомИБольшойСадCuration"
        assert navigator.open_home(studio.env, "Дом и большой сад") == opened

    def test_two_windows_get_one_curator(self, studio: Studio, monkeypatch) -> None:
        slow(monkeypatch, "create_ticket")
        env, gate = studio.env, threading.Barrier(4)

        def open_home(_: int) -> dict:
            gate.wait()
            return navigator.open_home(env, "Shell")

        with ThreadPoolExecutor(4) as pool:
            opened = list(pool.map(open_home, range(4)))
        assert {o["number"] for o in opened} == {"DUEA01"}
        assert [p.name for p in (studio.lab / "work").iterdir()] == ["DUEA01_ShellCuration"]
