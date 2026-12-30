"""Focus tabs: the files in `DuetData/intents/bb`, the service over them, and its routes."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import threading
import time
from datetime import datetime
from pathlib import Path

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from duet.core.config import get_duet_config_path, get_duet_data_path
from mcp_handler import get_tabs_service, init_services
from duet.core.scanner import Scanner
from server import create_app
from duet.core.services import deploy_instructions as deploy_module
from duet.core.services.agent_templates import AgentDeployError, AgentInstallError
from duet.core.services.entities import EntitiesService
from duet.core.services.orientation import OrientationService
from duet.core.services.tabs import colors, locks as locks_module, pages, service as service_module, store as store_module
from duet.core.services.tabs.locks import deploy_lock
from duet.core.services.tabs.pages import (
    PAGES_FILE, PageError, Pages, PageWriter, check_open_page, check_page, check_search, read_pages, render_pages,
)
from duet.core.services.tabs.store import TabError, TabStore
from duet.core.services.tabs.yaml_edit import YamlFileError, list_notes, load_mapping, set_key
from duet.core.services.tickets import model
from tests.fixtures import ManifestBuilder


def read_page(folder: Path) -> tuple[dict | None, str | None]:
    """The front page of the ticket in `folder`, and why its file can't be used."""
    found, error = read_pages(folder, "ABC001")
    return (found.front if found else None), error


def wait_until(check, timeout: float = 5) -> None:
    deadline = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.005)


class TestYamlEdit:
    @pytest.mark.parametrize("newline", ["\n", "\r\n"])
    def test_other_lines_stay_as_written(self, newline):
        text = newline.join(["# mine", "sectionId: sec_a  # the section", 'color: "#1f7a7a" # teal', "extra: [1, 2]", ""])
        edited = set_key(text, "color", "#6b3fa0")
        assert edited == text.replace("#1f7a7a", "#6b3fa0")
        paused = set_key(edited, "paused", "2026-12-18T17:40:00-07:00")
        assert paused == edited + f"paused: 2026-12-18T17:40:00-07:00{newline}"
        assert set_key(paused, "paused", None) == edited

    def test_lists_change_shape_without_touching_their_neighbors(self):
        text = "pinned: []\n# the row\nactive:\n  - ABC001\n  - ABC002\n\n# the end\nnote: kept\n"
        edited = set_key(set_key(text, "pinned", ["ABC003"]), "active", ["ABC002"])
        assert edited == "pinned:\n  - ABC003\n# the row\nactive:\n  - ABC002\n\n# the end\nnote: kept\n"
        assert set_key(edited, "active", []).endswith("active: []\n\n# the end\nnote: kept\n")

    def test_a_mapping_comes_and_goes_without_touching_its_neighbors(self):
        text = "active:\n  - new-1 # mine\n# the end\n"
        one = set_key(text, "newIntents", {"new-1": "#1f7a7a"})
        assert one == text + 'newIntents:\n  new-1: "#1f7a7a"\n'
        two = set_key(one + "# after\nnote: kept\n", "newIntents", {"new-1": "#1f7a7a", "new-2": "#6b3fa0"})
        assert two == one + '  new-2: "#6b3fa0"\n# after\nnote: kept\n'
        assert set_key(one, "newIntents", None) == text

    @pytest.mark.parametrize("text", ["", "- a\n", "a: 1\na: 2\n", "a: [\n", "a: \x00\n", "!!set {test: null}\n"])
    def test_refuses_what_is_not_a_mapping(self, text):
        with pytest.raises(YamlFileError):
            load_mapping(text)

    def test_comments_of_a_list_stay_with_their_items(self):
        text = "active:\n  # first\n  - ABC001 # B\n  - ABC002 # C\n  - ABC003\n# after\n"
        edited = set_key(text, "active", ["ABC003", "ABC001"], list_notes(text))
        assert edited == "active:\n  - ABC003\n  # first\n  - ABC001 # B\n# after\n"

    def test_moving_an_item_there_and_back_restores_the_file(self):
        original = "pinned: []\nactive:\n  # one\n  - ABC001 # first\n  - ABC002 # second\n# end\n"
        text = original
        for _ in range(4):
            notes = list_notes(text)
            text = set_key(set_key(text, "pinned", ["ABC002"], notes), "active", ["ABC001"], notes)
            assert text == "pinned:\n  - ABC002 # second\nactive:\n  # one\n  - ABC001 # first\n# end\n"
            notes = list_notes(text)
            text = set_key(set_key(text, "pinned", [], notes), "active", ["ABC001", "ABC002"], notes)
            assert text == original

    def test_refuses_an_edit_that_would_damage_the_file(self):
        with pytest.raises(YamlFileError):
            set_key("{a: b}\n", "c", "d")


class TestColors:
    def test_first_color_comes_from_the_eight_primary_hues(self):
        assert colors.choose_color([], pick=lambda options: options[-1]) == "pink"
        assert colors.PRIMARY == ("red", "orange", "yellow", "green", "teal", "blue", "purple", "pink")

    def test_separation_uses_the_full_color_not_just_the_angle(self):
        assert colors.choose_color(["blue"]) == "yellow"
        assert colors.choose_color(["red", "blue"]) == "yellow"
        assert colors.choose_color(["red", "yellow"]) == "blue"

    def test_the_reserve_only_follows_the_eight_primaries(self):
        for start in colors.PRIMARY:
            row = [start]
            while len(row) < 11:
                choice = colors.choose_color(row)
                assert choice not in row
                assert (choice in colors.PRIMARY) == (len(row) < 8)
                row.append(choice)
            assert set(row[8:]) == {"lilac", "navy", "forest"}
            assert colors.choose_color([*row, *row[1:]]) == start

    def test_only_names_are_accepted_on_disk(self, tmp_path):
        store = TabStore(tmp_path / "bb")
        folder = store.folder("ABC001")
        folder.mkdir(parents=True)
        path = folder / "tab.yaml"
        for raw in ['"#8d232c"', '"crimson"', '4', '[red]']:
            path.write_text(f"sectionId: sec_a\ncolor: {raw}\n", encoding="utf-8")
            assert store.tab("ABC001").color is None
        path.write_text("sectionId: sec_a\ncolor: orange\n", encoding="utf-8")
        assert store.tab("ABC001").color == "orange"


@pytest.fixture
def tabs(tmp_path) -> TabStore:
    """Two active tabs, one pin, and one tab in the Basket."""
    store = TabStore(tmp_path / "bb")
    for number, color in (("ABC001", 0), ("ABC002", 1), ("ABCX01", 2), ("ABC009", 0)):
        folder = store.folder(number)
        folder.mkdir(parents=True)
        (folder / "tab.yaml").write_text(f'# {number}\nsectionId: sec_{number}\ncolor: "{colors.PALETTE[color]}"\nextra: 1\n', encoding="utf-8")
    (store.root / "tabs.yaml").write_text("pinned:\n  - ABCX01\nactive:\n  - ABC001\n  - ABC002\n", encoding="utf-8")
    return store


def row(store: TabStore) -> tuple[list[str], list[str]]:
    layout, _ = store.read()
    return list(layout.pinned), list(layout.active)


class TestStore:
    def test_moves_on_the_bar(self, tabs):
        tabs.place("ABC002", "active", "ABC001")
        assert row(tabs) == (["ABCX01"], ["ABC002", "ABC001"])
        tabs.place("ABC002", "active", None)
        assert row(tabs) == (["ABCX01"], ["ABC001", "ABC002"])
        tabs.place("ABC001", "pinned")
        assert row(tabs) == (["ABCX01", "ABC001"], ["ABC002"])
        tabs.place("ABC001", "active", "ABC777")
        assert row(tabs) == (["ABCX01"], ["ABC002", "ABC001"]), "a neighbor that left the row means the end"

    def test_repeating_a_request_changes_nothing(self, tabs):
        for request in (("ABC001", "pinned"), ("ABC002", "active"), ("ABC002", "basket")):
            tabs.place(*request)
            before = (tabs.root / "tabs.yaml").read_text(encoding="utf-8"), (tabs.folder(request[0]) / "tab.yaml").read_text(encoding="utf-8")
            tabs.place(*request)
            assert ((tabs.root / "tabs.yaml").read_text(encoding="utf-8"), (tabs.folder(request[0]) / "tab.yaml").read_text(encoding="utf-8")) == before

    def test_pause_and_return(self, tabs):
        original = (tabs.folder("ABC001") / "tab.yaml").read_text(encoding="utf-8")
        tabs.place("ABC001", "basket")
        assert row(tabs) == (["ABCX01"], ["ABC002"])
        assert (datetime.now().astimezone() - tabs.tab("ABC001").paused).total_seconds() < 60
        tabs.show("ABC001")
        assert row(tabs) == (["ABCX01"], ["ABC002", "ABC001"])
        assert (tabs.folder("ABC001") / "tab.yaml").read_text(encoding="utf-8") == original, "comments and other fields stay"

    @pytest.mark.parametrize("to, before", [("active", "ABC001"), ("active", None), ("pinned", None), ("basket", None)])
    def test_a_late_drag_does_not_bring_a_paused_tab_back(self, tabs, to, before):
        tabs.place("ABC002", "basket")
        tabs.place("ABC002", to, before)
        assert row(tabs) == (["ABCX01"], ["ABC001"])

    def test_a_pin_is_not_paused(self, tabs):
        tabs.place("ABCX01", "basket")
        assert row(tabs)[0] == ["ABCX01"] and tabs.tab("ABCX01").paused is None

    def test_a_tab_that_joins_the_row_gives_up_a_taken_color(self, tabs):
        tabs.show("ABC009")  # Has the color of ABC001.
        taken = {tabs.tab(n).color for n in ("ABC001", "ABC002", "ABCX01")}
        assert tabs.tab("ABC009").color not in taken and tabs.tab("ABC009").color in colors.PALETTE
        pinned = tabs.tab("ABCX01").color
        tabs.place("ABCX01", "active")
        assert tabs.tab("ABCX01").color == pinned, "nobody took it, so it stays"

    def test_no_tab_gets_the_color_of_a_pin(self, tabs):
        for n in range(10, 18):
            tabs.create(f"ABC0{n}", f"sec_{n}")
        on_bar = [tabs.tab(n).color for n in (*row(tabs)[0], *row(tabs)[1])]
        assert len(on_bar) == len(set(on_bar)) == len(colors.PALETTE)

    def test_creating_twice_keeps_the_first(self, tabs):
        assert tabs.create("ABC010", "sec_new") and not tabs.create("ABC010", "sec_other")
        assert tabs.tab("ABC010").section_id == "sec_new" and row(tabs)[1][-1] == "ABC010"
        tabs.place("ABC010", "basket")
        assert not tabs.create("ABC010", "sec_new")
        assert "ABC010" not in row(tabs)[1]

    @pytest.mark.parametrize("content", [b"", b"pinned: [\n", b"- ABC001\n", b"\xff\xfe", b"active: ABC001\n"])
    def test_an_unreadable_layout_is_set_aside(self, tabs, content):
        (tabs.root / "tabs.yaml").write_bytes(content)
        layout, found = tabs.read()
        assert layout.pinned == layout.active == () and len(found) == 4
        assert (tabs.root / "tabs.yaml.bad").read_bytes() == content
        assert "tabs.yaml.bad" in tabs.read()[0].errors[0], "the notice stays until the file is deleted"
        tabs.show("ABC001")
        assert row(tabs) == ([], ["ABC001"])

    def test_a_layout_that_can_not_be_read_right_now_is_not_set_aside(self, tabs, monkeypatch):
        def denied(self):
            raise PermissionError(13, "Permission denied")
        monkeypatch.setattr(Path, "read_bytes", denied)
        with pytest.raises(TabError, match="couldn't read"):
            tabs.layout()
        monkeypatch.undo()
        assert row(tabs) == (["ABCX01"], ["ABC001", "ABC002"])

    def test_without_the_layout_every_tab_is_in_the_basket(self, tabs):
        (tabs.root / "tabs.yaml").unlink()
        assert row(tabs) == ([], []) and len(tabs.read()[1]) == 4

    def test_odd_lines_in_the_layout(self, tabs):
        (tabs.root / "tabs.yaml").write_text("pinned: [ABC001]\nactive: [ABC001, ABC404, what, ABC002, ABC002]\n", encoding="utf-8")
        layout, _ = tabs.read()
        assert (layout.pinned, layout.active) == (("ABC001",), ("ABC002",)), "in both lists means pinned"
        assert "`what`" in layout.errors[0] and "ABC404" in layout.errors[1]

    def test_a_broken_tab_is_left_alone_and_can_still_be_paused(self, tabs):
        path = tabs.folder("ABC001") / "tab.yaml"
        path.write_text("sectionId: [\n", encoding="utf-8")
        assert "invalid YAML" in tabs.tab("ABC001").error
        tabs.place("ABC001", "basket")
        tabs.show("ABC001")
        assert path.read_text(encoding="utf-8") == "sectionId: [\n" and row(tabs)[1] == ["ABC002", "ABC001"]

    def test_one_bad_value_is_the_error_of_one_tab(self, tabs):
        path = tabs.folder("ABC001") / "tab.yaml"
        # The first is out of range in every time zone: it lies before year 1 in UTC.
        for value in ("0001-01-01T00:00:00+23:59", "oops", "[1]"):
            path.write_text(f"sectionId: sec_ABC002\npaused: {value}\n", encoding="utf-8")
            tab = tabs.tab("ABC001")
            assert "`paused`" in tab.error and tab.section_id == "sec_ABC002", "still counts as a claim to the section"
        assert len(tabs.read()[1]) == 4

    def test_a_moment_the_system_can_not_place_does_not_break_the_tab(self, tabs):
        # Year 1 in UTC: valid east of Greenwich, out of range west of it, and
        # refused by Windows, which knows no local time before 1970.
        path = tabs.folder("ABC001") / "tab.yaml"
        path.write_text("sectionId: sec_ABC002\npaused: 0001-01-01T00:00:00+00:00\n", encoding="utf-8")
        tab = tabs.tab("ABC001")
        assert tab.section_id == "sec_ABC002"
        assert tab.paused is not None or "`paused`" in tab.error

    def test_a_full_disk_leaves_the_tab_where_it_was(self, tabs, monkeypatch):
        def full(path, content):
            raise OSError(28, "No space left on device")
        monkeypatch.setattr(store_module, "replace_file", full)
        for request in (("ABC001", "basket"), ("ABC001", "pinned")):
            with pytest.raises(TabError, match="No space left.*The tab stays"):
                tabs.place(*request)
        with pytest.raises(TabError, match="No space left"):
            tabs.create("ABC010", "sec_new")
        monkeypatch.undo()
        assert row(tabs) == (["ABCX01"], ["ABC001", "ABC002"])

    def test_a_tab_is_back_even_if_the_time_of_its_pause_stays(self, tabs, monkeypatch):
        tabs.place("ABC001", "basket")
        real = store_module.replace_file

        def only_layout(path, content):
            if path.name != "tabs.yaml":
                raise OSError(28, "No space left on device")
            real(path, content)
        monkeypatch.setattr(store_module, "replace_file", only_layout)
        assert "ABC001" in tabs.show("ABC001").active

    def test_a_layout_that_can_not_be_edited_is_refused_not_damaged(self, tabs):
        path = tabs.root / "tabs.yaml"
        path.write_text("{pinned: [], active: [ABC001, ABC002]}\n", encoding="utf-8")
        with pytest.raises(TabError, match="can't be changed|invalid YAML"):
            tabs.place("ABC001", "pinned")
        assert path.read_text(encoding="utf-8") == "{pinned: [], active: [ABC001, ABC002]}\n"

    @pytest.mark.parametrize("failing", ["tab.yaml", "tabs.yaml"])
    def test_a_crash_between_the_two_writes_of_a_pause(self, tabs, monkeypatch, failing):
        """The replacement of `tabs.yaml` decides. Before it the tab is on the bar, and a retry finishes."""
        real = store_module.replace_file

        def crash(path, content):
            if path.name == failing:
                raise KeyboardInterrupt
            real(path, content)

        monkeypatch.setattr(store_module, "replace_file", crash)
        with pytest.raises(KeyboardInterrupt):
            tabs.place("ABC001", "basket")
        monkeypatch.undo()
        assert row(tabs)[1] == ["ABC001", "ABC002"]
        tabs.place("ABC001", "basket")
        assert row(tabs)[1] == ["ABC002"]

    def test_two_windows_at_once_leave_every_tab_in_one_place(self, tabs):
        def shuffle(number):
            for i in range(30):
                tabs.place(number, ("active", "pinned")[i % 2], None)
        workers = [threading.Thread(target=shuffle, args=(n,)) for n in ("ABC001", "ABC002", "ABCX01")]
        [w.start() for w in workers]
        [w.join() for w in workers]
        pinned, active = row(tabs)
        assert sorted(pinned + active) == ["ABC001", "ABC002", "ABCX01"]


class TestNewIntents:
    """Tabs without a ticket: lines of `tabs.yaml` and nothing else."""

    def test_they_join_the_row_with_colors_of_their_own_and_move_like_the_others(self, tabs):
        assert [tabs.add_new_intent(), tabs.add_new_intent()] == ["new-1", "new-2"]
        before = tabs.layout()
        assert before.active[-2:] == ("new-1", "new-2")
        shown = [tabs.tab(n).color for n in (*before.pinned, *before.active) if not n.startswith("new")]
        assert len({*shown, *before.new_colors.values()}) == len(shown) + 2
        tabs.place("new-2", "active", before.active[0])
        tabs.place(before.active[0], "active", "new-1")
        after = tabs.layout()
        assert after.active == ("new-2", *before.active[1:-2], before.active[0], "new-1")
        assert after.new_colors == before.new_colors and not after.errors

    def test_one_can_be_the_very_first_tab(self, tmp_path):
        store = TabStore(tmp_path / "intents" / "bb")
        assert store.add_new_intent() == "new-1" and store.layout().active == ("new-1",)

    def test_off_the_bar_they_are_gone(self, tabs):
        text = (tabs.root / "tabs.yaml").read_bytes()
        tabs.add_new_intent()
        tabs.place("new-1", "pinned")
        assert "new-1" in tabs.layout().active, "can't be pinned"
        tabs.place("new-1", "basket")
        assert (tabs.root / "tabs.yaml").read_bytes() == text
        tabs.place("new-1", "active", None)
        assert (tabs.root / "tabs.yaml").read_bytes() == text, "a late drag doesn't bring it back"

    def test_a_new_tab_takes_the_place_and_the_color(self, tabs):
        tabs.add_new_intent(), tabs.add_new_intent()
        before = tabs.layout()
        assert tabs.create("ABC050", "sec_new", "new-1")
        after = tabs.layout()
        assert after.active == tuple("ABC050" if n == "new-1" else n for n in before.active)
        assert tabs.tab("ABC050").color == before.new_colors["new-1"]
        assert after.new_colors == {"new-2": before.new_colors["new-2"]}

    def test_a_tab_from_the_basket_takes_the_place(self, tabs):
        tabs.place("ABC001", "basket")
        color = tabs.tab("ABC001").color
        tabs.add_new_intent()
        tabs.place("new-1", "active", "ABC002")
        row = tabs.layout().active
        tabs.show("ABC001", "new-1")
        assert tabs.layout().active == tuple("ABC001" if n == "new-1" else n for n in row)
        assert tabs.tab("ABC001").color == color

    def test_a_tab_on_the_bar_stays_and_the_new_intent_goes(self, tabs):
        before = tabs.layout()
        tabs.add_new_intent()
        tabs.show("ABC002", "new-1")
        assert tabs.layout() == before

    def test_one_closed_meanwhile_leaves_the_end_of_the_row(self, tabs):
        tabs.create("ABC050", "sec_new", "new-7")
        assert tabs.layout().active[-1] == "ABC050"

    def test_odd_lines(self, tabs):
        (tabs.root / "tabs.yaml").write_text("pinned: [new-3]\nactive: [new-1, new-2, new-0]\nnewIntents:\n  new-1: red\n  new-9: '#1f7a7a'\n", encoding="utf-8")
        layout, _ = tabs.read()
        assert (layout.pinned, layout.active, layout.new_colors) == ((), ("new-1", "new-2"), {"new-1": "red"})
        assert [error.split("`")[1] for error in layout.errors] == ["new-3", "new-0"]


class TestPages:
    @pytest.mark.parametrize("page", [
        {"file": "@Lab/notes/a b.md"}, {"url": "https://example.com/path?q=1", "scroll": 300}, {"thread": "thr_example"}])
    def test_round_trip(self, tmp_path, page):
        (tmp_path / PAGES_FILE).write_text(render_pages(Pages(front=check_page(page))), encoding="utf-8")
        assert read_page(tmp_path) == (page, None)

    def test_open_pages_round_trip_beside_the_front_page(self, tmp_path):
        kept = ({"file": "@Lab/notes/a b.md"}, {"file": "@Repo.git"}, {"url": "https://example.com/", "scroll": 12})
        for front in (None, {"thread": "thr_a"}, {"file": "@Lab/notes/a b.md"}):
            (tmp_path / PAGES_FILE).write_text(render_pages(Pages(front, kept)), encoding="utf-8")
            assert read_pages(tmp_path, "ABC001") == (Pages(front, kept), None)
        (tmp_path / PAGES_FILE).write_text(render_pages(Pages()), encoding="utf-8")
        assert read_pages(tmp_path, "ABC001") == (Pages(), None)

    def test_the_earlier_form_is_the_front_page(self, tmp_path):
        (tmp_path / PAGES_FILE).write_text("- thread: thr_a\n", encoding="utf-8")
        assert read_pages(tmp_path, "ABC001") == (Pages(front={"thread": "thr_a"}), None)

    def test_an_address_has_one_spelling(self):
        assert check_page({"file": " @Lab\\notes//a.md/ "}) == {"file": "@Lab/notes/a.md"}
        assert check_page({"file": "@Lab/"}) == {"file": "@Lab"}
        assert check_page({"file": "@Lab/и\u0306.md"}) == {"file": "@Lab/й.md"}, "NFC: macOS hands out NFD"

    def test_a_thread_is_not_kept_open(self):
        with pytest.raises(PageError):
            check_open_page({"thread": "thr_a"})

    def test_a_file_written_by_hand(self, tmp_path):
        (tmp_path / PAGES_FILE).write_text(
            'open:\n  - file: "@Lab/a.md"\n  - file: "@ABC001/notepad.md"\n  - file: "@Lab/a.md/"\n', encoding="utf-8")
        assert read_pages(tmp_path, "ABC001") == (Pages(open=({"file": "@Lab/a.md"},)), None), "no notepad, no repeats"
        twice = 'open:\n  - file: "@Lab/a.md"\nopen:\n  - file: "@Lab/b.md"\n'
        for text in ("pinned: []\n", "open: no\n", "open:\n  - thread: thr_a\n", twice,
                     'open:\n  - file: "@Lab/a.md"\n    file: "@Lab/b.md"\n'):
            (tmp_path / PAGES_FILE).write_text(text, encoding="utf-8")
            found, error = read_pages(tmp_path, "ABC001")
            assert found is None and PAGES_FILE in error, text

    def test_a_search_round_trip_beside_other_pages(self, tmp_path):
        search = check_search({"search": "s_abc123", "in": ["@Lab/notes", "@Repo.git"], "query": "Корзина \"x\"",
                               "regex": True, "include": ["*.md"], "exclude": ["*.mp4", " *.mp4 ", ""]})
        assert search == {"search": "s_abc123", "in": ["@Lab/notes", "@Repo.git"], "query": 'Корзина "x"', "regex": True,
                          "case": False, "word": False, "include": ["*.md"], "exclude": ["*.mp4"]}
        kept = ({"file": "@Lab/a.md"}, search, {"url": "https://example.com/"})
        (tmp_path / PAGES_FILE).write_text(render_pages(Pages({"search": "s_abc123"}, kept)), encoding="utf-8")
        assert read_pages(tmp_path, "ABC001") == (Pages({"search": "s_abc123"}, kept), None)

    def test_a_search_is_defined_in_open_and_referred_to_elsewhere(self):
        assert check_page({"search": "s_abc123"}) == {"search": "s_abc123"}
        for page in ({"search": "s_abc123", "in": ["@Lab"]}, {"search": "x"}, {"search": "s_ABC123"}):
            with pytest.raises(PageError):
                check_page(page)
        assert check_open_page({"search": "s_abc123", "in": ["@Lab/"]})["in"] == ["@Lab"]
        for page in ({"search": "s_abc123"}, {"search": "s_abc123", "in": []}, {"search": "s_abc123", "in": ["notes"]},
                     {"search": "s_abc123", "in": ["@Lab"], "regex": "yes"}, {"search": "s_abc123", "in": ["@Lab"], "x": 1},
                     {"search": "s_abc123", "in": ["@Lab"], "query": "a\nb"}, {"search": "s_abc123", "in": ["@Lab"], "include": "*.md"}):
            with pytest.raises(PageError):
                check_open_page(page)

    def test_one_search_defined_twice_is_not_resolved_by_a_guess(self, tmp_path):
        a = check_search({"search": "s_abc123", "in": ["@Lab"], "query": "a"})
        b = {**a, "query": "b"}
        (tmp_path / PAGES_FILE).write_text(render_pages(Pages(open=(a, a))), encoding="utf-8")
        assert read_pages(tmp_path, "ABC001") == (Pages(open=(a,)), None), "the same text twice is a repeat"
        (tmp_path / PAGES_FILE).write_text(render_pages(Pages(open=(a, b))), encoding="utf-8")
        found, error = read_pages(tmp_path, "ABC001")
        assert found is None and "s_abc123" in error

    def test_a_search_is_created_changed_in_place_and_closed_by_its_id(self, tmp_path):
        writer, f = PageWriter(lambda number: tmp_path), {"file": "@Lab/a.md"}
        one = check_search({"search": "s_one111", "in": ["@Lab"], "query": "a"})
        twin = {**one, "search": "s_two222"}
        assert writer.set_open("ABC001", one, True) == (one,)
        assert writer.set_open("ABC001", f, True) == (one, f)
        assert writer.set_open("ABC001", twin, True) == (one, f, twin), "the same search twice is two pages"
        changed = {**one, "query": "b"}
        assert writer.set_open("ABC001", changed, True) == (one, f, twin), "opening doesn't change a search"
        assert writer.update_search("ABC001", changed) == (changed, f, twin), "a change keeps the place"
        assert writer.set_open("ABC001", {"search": "s_one111"}, False) == (f, twin)
        assert writer.update_search("ABC001", changed) == (f, twin), "a late change doesn't bring a closed search back"

    def test_the_results_of_an_open_search_are_kept_beside_its_ticket(self, tmp_path, monkeypatch):
        writer = PageWriter(lambda number: tmp_path)
        search = check_search({"search": "s_abc123", "in": ["@Lab"], "query": "x"})
        report = '---\nformat: "duet-search-results/1"\nsearch: "s_abc123"\n---\n'
        with pytest.raises(PageError, match="isn't open"):
            writer.write_report("ABC001", "s_abc123", report)
        assert not (tmp_path / "searches").exists(), "a closed search leaves nothing behind"
        writer.set_open("ABC001", search, True)
        assert writer.write_report("ABC001", "s_abc123", report) == "@ABC001/searches/s_abc123.md"
        assert (tmp_path / "searches/s_abc123.md").read_text(encoding="utf-8") == report
        for text, reason in (("# notes\n", "must start"), (report + "x" * pages.MAX_REPORT_BYTES, "at most")):
            with pytest.raises(PageError, match=reason):
                writer.write_report("ABC001", "s_abc123", text)
        assert (tmp_path / "searches/s_abc123.md").read_text(encoding="utf-8") == report, "the previous report stays"
        with pytest.raises(PageError):
            writer.write_report("ABC001", "../x", report)

    def test_a_results_folder_that_leads_elsewhere_is_refused(self, tmp_path):
        ticket, elsewhere = tmp_path / "ticket", tmp_path / "elsewhere"
        ticket.mkdir()
        elsewhere.mkdir()
        (ticket / "searches").symlink_to(elsewhere)
        writer = PageWriter(lambda number: ticket)
        writer.set_open("ABC001", check_search({"search": "s_abc123", "in": ["@Lab"]}), True)
        with pytest.raises(PageError, match="not a plain folder"):
            writer.write_report("ABC001", "s_abc123", '---\nformat: "duet-search-results/1"\n---\n')
        assert os.listdir(elsewhere) == []

    def test_closing_a_search_deletes_its_report_unless_the_report_is_pinned(self, tmp_path):
        writer = PageWriter(lambda number: tmp_path)
        one = check_search({"search": "s_abc123", "in": ["@Lab"]})
        two = check_search({"search": "s_def456", "in": ["@Lab"]})
        report = lambda id: f'---\nformat: "duet-search-results/1"\nsearch: "{id}"\n---\n'
        for search in (one, two):
            writer.set_open("ABC001", search, True)
            writer.write_report("ABC001", search["search"], report(search["search"]))
        pinned = {"file": "@ABC001/searches/s_def456.md"}
        writer.set_open("ABC001", pinned, True)
        assert writer.close_search("ABC001", "s_abc123") == ((two, pinned), ["@ABC001/searches/s_abc123.md"], None)
        assert not (tmp_path / "searches/s_abc123.md").exists()
        assert writer.close_search("ABC001", "s_def456") == ((pinned,), [], None), "a pinned report stays"
        writer.set_open("ABC001", pinned, False)
        assert writer.close_search("ABC001", "s_def456") == ((), [], None), "closing again takes nothing"
        assert (tmp_path / "searches/s_def456.md").exists()

    def test_only_this_searchs_own_report_is_deleted(self, tmp_path):
        writer = PageWriter(lambda number: tmp_path)
        (tmp_path / "searches").mkdir()
        mine = tmp_path / "searches/s_abc123.md"
        for text in ("my own notes\n", '---\nformat: "duet-search-results/1"\nsearch: "s_other1"\n---\n'):
            mine.write_text(text, encoding="utf-8")
            writer.set_open("ABC001", check_search({"search": "s_abc123", "in": ["@Lab"]}), True)
            assert writer.close_search("ABC001", "s_abc123")[1] == []
            assert mine.read_text(encoding="utf-8") == text

    def test_opening_and_closing(self, tmp_path):
        writer, a, b = PageWriter(lambda number: tmp_path), {"file": "@Lab/a.md"}, {"file": "@Lab/b"}
        assert writer.set_open("ABC001", {"file": "@ABC001/Notepad.md"}, True) == ()
        assert writer.set_open("ABC001", a, False) == () and os.listdir(tmp_path) == [], "nothing to write"
        assert writer.set_open("ABC001", a, True) == (a,)
        assert writer.set_open("ABC001", b, True) == (a, b)
        assert writer.set_open("ABC001", a, True) == (a, b), "again changes nothing, the order included"
        assert writer.set_open("ABC001", a, False) == (b,)
        assert read_pages(tmp_path, "ABC001") == (Pages(open=(b,)), None) and os.listdir(tmp_path) == [PAGES_FILE]

    def test_the_front_page_and_the_open_pages_keep_each_other(self, tmp_path):
        writer, a = PageWriter(lambda number: tmp_path), {"file": "@Lab/a.md"}
        writer.save("ABC001", {"thread": "thr_a"})
        writer.set_open("ABC001", a, True)
        wait_until(lambda: writer.pending("ABC001") is None)
        writer.save("ABC001", {"thread": "thr_b"})
        wait_until(lambda: writer.pending("ABC001") is None)
        assert read_pages(tmp_path, "ABC001") == (Pages({"thread": "thr_b"}, (a,)), None)

    def test_a_file_that_cannot_be_read_is_never_replaced(self, tmp_path):
        broken = b"open: [\n"
        (tmp_path / PAGES_FILE).write_bytes(broken)
        writer = PageWriter(lambda number: tmp_path)
        with pytest.raises(PageError, match="invalid YAML"):
            writer.set_open("ABC001", {"file": "@Lab/a.md"}, True)
        writer.save("ABC001", {"thread": "thr_a"})
        wait_until(lambda: writer.pending("ABC001") is None)
        assert (tmp_path / PAGES_FILE).read_bytes() == broken, "and the writer doesn't try forever"

    def test_a_key_set_twice_is_not_resolved_by_a_guess(self, tmp_path):
        twice = b'open:\n  - file: "@Lab/a.md"\nopen:\n  - file: "@Lab/b.md"\n'
        (tmp_path / PAGES_FILE).write_bytes(twice)
        writer = PageWriter(lambda number: tmp_path)
        writer.save("ABC001", {"thread": "thr_a"})
        wait_until(lambda: writer.pending("ABC001") is None)
        assert (tmp_path / PAGES_FILE).read_bytes() == twice

    def test_the_front_page_is_saved_under_its_one_address(self, tmp_path):
        writer = PageWriter(lambda number: tmp_path, lambda page: {"file": "@ABC001/INDEX.md"} if "file" in page else page)
        writer.save("ABC001", {"file": "@Lab/work/ABC001_PlainThing/INDEX.md"})
        wait_until(lambda: writer.pending("ABC001") is None)
        assert read_page(tmp_path) == ({"file": "@ABC001/INDEX.md"}, None)

    def test_a_folder_that_moved_is_not_a_ticket_without_pages(self, tmp_path):
        old, new, a = tmp_path / "work", tmp_path / "archive", {"file": "@Lab/a.md"}
        new.mkdir()
        (new / PAGES_FILE).write_text(render_pages(Pages(open=(a,))), encoding="utf-8")
        places = iter([old, new])
        writer = PageWriter(lambda number: next(places))
        writer.save("ABC001", {"thread": "thr_a"})
        wait_until(lambda: writer.pending("ABC001") is None)
        assert read_pages(new, "ABC001") == (Pages({"thread": "thr_a"}, (a,)), None) and not old.exists()

    @pytest.mark.parametrize("page", [
        None, {}, {"file": "notes.md"}, {"file": "@Lab/../x"}, {"thread": "x"}, {"url": "ftp://a"}, {"url": "javascript:1"},
        {"url": "https://me:pw@example.com"}, {"url": "https://a", "thread": "thr_a"}, {"thread": "thr_a", "scroll": 1},
        {"url": "https://a", "scroll": -1}, {"url": "https://a", "scroll": float("nan")}, {"url": "https://a\nb"}, {"url": "https://a", "x": 1}])
    def test_refused(self, page):
        with pytest.raises(PageError):
            check_page(page)

    def test_an_unreadable_file_is_not_an_absent_one(self, tmp_path):
        assert read_page(tmp_path) == (None, None)
        (tmp_path / PAGES_FILE).write_text("- file: [\n", encoding="utf-8")
        page, error = read_page(tmp_path)
        assert page is None and PAGES_FILE in error

    def test_a_page_is_kept_in_memory_until_the_folder_is_back(self, tmp_path, monkeypatch):
        monkeypatch.setattr(pages, "RETRY_DELAYS_SECONDS", (0.01,))
        folder = tmp_path / "ticket"
        writer = PageWriter(lambda number: folder)
        writer.save("ABC001", {"thread": "thr_a"})
        wait_until(lambda: writer.pending("ABC001")[1])
        writer.save("ABC001", {"thread": "thr_b"})
        assert writer.pending("ABC001")[0] == {"thread": "thr_b"} and not folder.exists(), "the folder is never created"
        folder.mkdir()
        wait_until(lambda: writer.pending("ABC001") is None)
        assert read_page(folder)[0] == {"thread": "thr_b"} and os.listdir(folder) == [PAGES_FILE]

    def test_a_folder_that_moves_while_the_file_is_replaced(self, tmp_path, monkeypatch):
        old, new, a = tmp_path / "work", tmp_path / "archive", {"file": "@Lab/a.md"}
        old.mkdir()
        (old / PAGES_FILE).write_text(render_pages(Pages(open=(a,))), encoding="utf-8")
        real_replace, moves = os.replace, []

        def replace_after_a_move(src, dst):
            # The ticket moves after its file was read and the new one written beside it.
            if not moves:
                moves.append(old.rename(new))
            return real_replace(src, dst)

        monkeypatch.setattr(os, "replace", replace_after_a_move)
        writer = PageWriter(lambda number: old if old.exists() else new)
        writer.save("ABC001", {"thread": "thr_a"})
        wait_until(lambda: writer.pending("ABC001") is None)
        assert moves and not old.exists()
        assert read_pages(new, "ABC001") == (Pages({"thread": "thr_a"}, (a,)), None)
        assert os.listdir(new) == [PAGES_FILE], "the temporary file that moved along is replaced"

@pytest.fixture
def lab(db, duet_data_builder, monkeypatch):
    """A business `Lab` (ABC) with a desk `Desk`, an agent `Helper`, and tabs of three of its tickets."""
    builder = duet_data_builder
    builder.add_root_workspace("Lab")
    builder.build(monkeypatch)
    root = builder.get_root_workspace_path(0)
    ManifestBuilder.workspace(root, "Lab", icon="🏢", ticket_code="ABC")
    ManifestBuilder.workspace(root / "Desk", "Desk", icon="🐚", ticket_code="inherit")
    tickets = {
        "work/ABCX01_OldName": '---\nadditional-projects: ["@Desk"]\n---\n\n# ABCX01 — The Program: part 2\n',
        "work/ABC001_PlainThing": "---\nparent: ABCX01\n---\n\nNo heading here.\n",
        "archive/202612/ABC002_Done": "---\nicon: ✅\n---\n\n# ABC002\n",
        "backlog/ABC003_Later": "---\n---\n",
    }
    for folder, text in tickets.items():
        (root / folder).mkdir(parents=True)
        (root / folder / "INDEX.md").write_text(text, encoding="utf-8")
    Scanner(db).scan()
    service = OrientationService(db)
    init_services(service, EntitiesService(db), time.time())
    store = service.tab_store
    store.root.mkdir(parents=True)
    for number in ("ABCX01", "ABC001", "ABC002"):
        store.create(number, f"sec_{number}")
    return {"root": root, "store": store, "service": service}


@pytest_asyncio.fixture
async def local(lab):
    transport = ASGITransport(app=create_app())
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1:19680") as client:
        yield client


async def listed(client) -> dict[str, dict]:
    response = await client.get("/tabs")
    assert response.status_code == 200, response.text
    return {tab["ticket"]: tab for tab in response.json()["tabs"]}


@pytest.mark.asyncio
class TestRoutes:
    async def test_a_tab_names_the_projects_of_its_ticket(self, lab, local):
        tabs = await listed(local)
        assert tabs["ABCX01"]["projects"] == ["Desk", "Lab"]
        assert tabs["ABC001"]["projects"] == ["Desk", "Lab"], "a child without its own list takes its parent's"
        assert tabs["ABC002"]["projects"] == ["Lab"]
        index = lab["root"] / "work/ABCX01_OldName/INDEX.md"
        index.write_text('---\nadditional-projects: ["@Gone", "@Desk", "@Lab"]\n---\n', encoding="utf-8")
        program = (await listed(local))["ABCX01"]
        assert program["projects"] == ["Desk", "Lab"], "what leads nowhere is left out, the rest stays"
        assert "@Gone" in program["errors"][0]
        shutil.rmtree(index.parent)
        assert (await listed(local))["ABCX01"]["projects"] == []
        await local.post("/tabs/new-intent", json={})
        assert (await listed(local))[None]["projects"] == []

    async def test_a_project_offers_the_agents_its_new_ticket_will(self, lab, local):
        def declare(project: Path, agents: dict) -> None:
            path = project / "context.json"
            path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), "agents": agents}), encoding="utf-8")

        async def shelf(query: str) -> list[tuple]:
            answer = await local.get("/agents" + query)
            assert answer.status_code == 200, answer.text
            return [(row["name"], row["visible"], row["rank"], row["offered_by"]) for row in answer.json()["agents"]]

        folder = lab["root"] / "instructions/core/agents"
        folder.mkdir(parents=True, exist_ok=True)
        for name in ("Host", "Keeper", "DeskHand"):
            (folder / f"{name}.md").write_text(f"---\nname: {name}\ndescription: x\n---\nPrompt.\n", encoding="utf-8")
        declare(lab["root"], {"Host": "subtree", "Keeper": "project"})
        declare(lab["root"] / "Desk", {"DeskHand": "project", "Host": "subtree"})
        shelves = {}
        for name in ("Lab", "Desk"):
            before = await shelf(f"?project={name}")
            made = await local.post("/navigator/open", json={"project": name, "new": ""})
            assert before == await shelf(f"?ticket={made.json()['ticket']['number']}")
            shelves[name] = [(row[0], row[3]) for row in sorted((r for r in before if r[1]), key=lambda r: r[2])]
        assert shelves == {"Lab": [("Host", "Lab"), ("Keeper", "Lab")],
                           "Desk": [("DeskHand", "Desk"), ("Host", "Desk"), ("Keeper", "Lab")]}

    async def test_a_shelf_is_refused_where_no_ticket_can_be_made(self, lab, local):
        assert (await local.get("/agents?project=Nowhere")).status_code == 404
        assert (await local.get("/agents?project=Lab&ticket=ABC001")).status_code == 400
        index = lab["root"] / "INDEX.md"
        index.write_text(index.read_text(encoding="utf-8").replace("ticket-code: ABC", "x: y"), encoding="utf-8")
        refused = await local.get("/agents?project=Lab")
        assert refused.status_code == 409 and "ticket-code" in refused.json()["error"]

    @pytest.mark.parametrize("name, was, now, reason", [
        ("Lab", "ticket-code: ABC", "ticket-code: XYZ", "last scan"),
        ("Lab", 'name: "Lab"', "name: Other", "is named Other"),
        ("Desk", "ticket-code: inherit", "ticket-code: ABC", "also declared"),
    ])
    async def test_a_shelf_is_refused_like_the_ticket_would_be(self, lab, local, name, was, now, reason):
        index = (lab["root"] if name == "Lab" else lab["root"] / name) / "INDEX.md"
        text = index.read_text(encoding="utf-8")
        assert was in text
        index.write_text(text.replace(was, now), encoding="utf-8")
        shelf = await local.get("/agents?project=Lab")
        ticket = await local.post("/navigator/open", json={"project": "Lab", "new": ""})
        assert (shelf.status_code, ticket.status_code) == (409, 409)
        assert reason in shelf.json()["error"] and reason in ticket.json()["error"]

    async def test_a_tab_shows_its_ticket(self, lab, local):
        found = await listed(local)
        program, plain, done = (found[n] for n in ("ABCX01", "ABC001", "ABC002"))
        assert (program["name"], program["icon"]) == ("The Program: part 2", "🐚")
        assert (plain["name"], plain["icon"]) == ("Plain Thing", "🐚"), "inherited from the parent"
        assert (done["name"], done["icon"], done["shelf"]) == ("Done", "✅", "archive")
        assert program["sectionId"] == "sec_ABCX01" and program["errors"] == []
        assert program["page"] is None and program["open"] == [] and "filesRoot" not in program

    async def test_order_and_basket(self, lab, local):
        for number, day in (("ABC001", 18), ("ABCX01", 11)):
            response = await local.post("/tabs/place", json={"tab": number, "to": "basket"})
            assert response.status_code == 200
            path = lab["store"].folder(number) / "tab.yaml"
            path.write_text(set_key(path.read_text(encoding="utf-8"), "paused", f"2026-12-{day}T10:00:00+00:00"), encoding="utf-8")
        assert response.json() == {"pinned": [], "active": ["ABC002"]}
        assert [(t, tab["place"]) for t, tab in (await listed(local)).items()] == [
            ("ABC002", "active"), ("ABC001", "basket"), ("ABCX01", "basket")]

    async def test_errors_stay_with_their_tab(self, lab, local):
        import shutil
        shutil.rmtree(lab["root"] / "work/ABC001_PlainThing")
        (lab["store"].folder("ABC002") / "tab.yaml").write_text("sectionId: sec_ABCX01\n", encoding="utf-8")
        found = await listed(local)
        assert found["ABC001"]["name"] is None and "not found" in found["ABC001"]["errors"][0]
        assert found["ABC001"]["sectionId"] == "sec_ABC001"
        for number in ("ABC002", "ABCX01"):
            assert found[number]["sectionId"] is None and "same section" in found[number]["errors"][0]

    async def test_create(self, lab, local):
        body = {"ticket": "abc003", "sectionId": "sec_new"}
        first, second = [(await local.post("/tabs/create", json=body)).json() for _ in range(2)]
        assert (first["created"], second["created"]) == (True, False)
        assert first["tab"] == second["tab"] and first["tab"]["name"] == "Later" and first["tab"]["place"] == "active"
        missing = await local.post("/tabs/create", json={"ticket": "ABC777", "sectionId": "sec_x"})
        assert missing.status_code == 409 and not lab["store"].folder("ABC777").exists()

    async def test_the_last_page(self, lab, local, monkeypatch):
        page = {"url": "https://example.com/a", "scroll": 120}
        assert (await local.post("/tabs/save-page", json={"ticket": "ABC001", "page": page})).json() == {"ok": True}
        assert (await listed(local))["ABC001"]["page"] == page, "right away, from memory or disk"
        service = get_tabs_service()
        wait_until(lambda: service._pages.pending("ABC001") is None)
        assert read_page(lab["root"] / "work/ABC001_PlainThing")[0] == page

        def offline(*args, **kwargs):
            raise OSError("the drive is offline")
        real = service_module.list_ticket_folders
        monkeypatch.setattr(pages, "RETRY_DELAYS_SECONDS", (0.01,))
        monkeypatch.setattr("duet.core.services.tabs.service.list_ticket_folders", offline)
        await local.post("/tabs/save-page", json={"ticket": "ABC001", "page": {"thread": "thr_new"}})
        wait_until(lambda: service._pages.pending("ABC001")[1])
        tab = (await listed(local))["ABC001"]
        assert tab["page"] == {"thread": "thr_new"} and "isn't saved yet" in tab["errors"][0]
        bad = await local.post("/tabs/save-page", json={"ticket": "ABC001", "page": {"url": "file:///etc"}})
        assert bad.status_code == 409
        monkeypatch.setattr("duet.core.services.tabs.service.list_ticket_folders", real)
        wait_until(lambda: service._pages.pending("ABC001") is None)
        assert read_page(lab["root"] / "work/ABC001_PlainThing")[0] == {"thread": "thr_new"}

    async def test_pause_does_not_wait_for_tickets(self, lab, local, monkeypatch):
        monkeypatch.setattr(model, "LOCK_TIMEOUT_SECONDS", 0.2)
        held, release = threading.Event(), threading.Event()

        def stall():
            with model.disk_lock():
                held.set()
                release.wait(10)

        worker = threading.Thread(target=stall)
        worker.start()
        held.wait(5)
        try:
            started = time.monotonic()
            paused = await local.post("/tabs/place", json={"tab": "ABC001", "to": "basket"})
            saved = await local.post("/tabs/save-page", json={"ticket": "ABC001", "page": {"thread": "thr_a"}})
            assert paused.status_code == saved.status_code == 200 and time.monotonic() - started < 0.2
            assert (await local.get("/tabs")).status_code == 503
        finally:
            release.set()
            worker.join()
        assert (await listed(local))["ABC001"]["place"] == "basket"

    async def test_stalled_polls_leave_room_for_a_pause(self, lab, local, monkeypatch):
        entered, release, real = threading.Event(), threading.Event(), service_module.read_tickets

        def stalled(*args, **kwargs):
            entered.set()
            assert release.wait(20)
            return real(*args, **kwargs)
        monkeypatch.setattr("duet.core.services.tabs.service.read_tickets", stalled)
        polls = [asyncio.create_task(local.get("/tabs")) for _ in range(60)]
        while not entered.is_set():
            await asyncio.sleep(0.005)
        try:
            paused = await asyncio.wait_for(local.post("/tabs/place", json={"tab": "ABC001", "to": "basket"}), 5)
            saved = await asyncio.wait_for(
                local.post("/tabs/save-page", json={"ticket": "ABC001", "page": {"thread": "thr_a"}}), 5)
            assert paused.status_code == saved.status_code == 200
            assert (await asyncio.wait_for(local.get("/duet-data-path"), 5)).status_code == 200
        finally:
            assert not any(poll.done() for poll in polls), "they really wait"
            release.set()
            answers = await asyncio.gather(*polls)
        assert {answer.status_code for answer in answers} == {200}

    async def test_the_ticket_and_its_page_are_read_under_one_lock(self, lab, local, monkeypatch):
        held = []
        monkeypatch.setattr("duet.core.services.tabs.tickets.read_pages",
                            lambda folder, number: (held.append(model._disk_lock._is_owned()), (Pages(), None))[1])
        await listed(local)
        assert held and all(held)

    async def test_a_broken_tab_still_claims_its_section(self, lab, local):
        (lab["store"].folder("ABC001") / "tab.yaml").write_text("sectionId: sec_ABCX01\npaused: oops\n", encoding="utf-8")
        found = await listed(local)
        for number in ("ABC001", "ABCX01"):
            assert found[number]["sectionId"] is None and "same section" in found[number]["errors"][0]

    async def test_opening_from_the_navigator(self, lab, local):
        async def open_ticket(**body):
            response = await local.post("/navigator/open", json=body)
            assert response.status_code == 200, response.text
            return response.json()

        later = await open_ticket(existing="ABC003")
        assert later["ticket"]["name"] == "Later" and later["tab"] is None
        assert (lab["root"] / "work/ABC003_Later").is_dir(), "opening takes a ticket out of the backlog"
        created = await open_ticket(workspace="Desk", new="fresh idea")
        assert created["ticket"] == {"number": "ABC004", "name": "Fresh Idea", "icon": "🐚"} and created["tab"] is None
        homes = [await open_ticket(workspace=name, home=True) for name in ("Desk", "Lab", "Desk", "Lab")]
        assert [home["ticket"]["number"] for home in homes] == ["ABCA01", "ABCA02", "ABCA01", "ABCA02"]
        assert homes[0]["ticket"]["name"] == "Desk Curation"

        await local.post("/tabs/place", json={"tab": "ABC001", "to": "basket"})
        back = await open_ticket(existing="ABC001")
        assert back["tab"]["place"] == "active" and lab["store"].layout().active[-1] == "ABC001"
        await local.post("/tabs/place", json={"tab": "ABC001", "to": "pinned"})
        assert (await open_ticket(existing="ABC001"))["tab"]["place"] == "pinned", "a tab on the bar keeps its place"

    async def test_a_new_intent_becomes_a_ticket(self, lab, local):
        row = [tab["ticket"] for tab in (await local.get("/tabs")).json()["tabs"] if tab["place"] == "active"]
        answer = (await local.post("/tabs/new-intent", json={})).json()["tab"]
        assert (answer["ticket"], answer["new"], answer["place"], answer["errors"]) == (None, "new-1", "active", [])
        assert answer in (await local.get("/tabs")).json()["tabs"]
        await local.post("/tabs/place", json={"tab": "new-1", "to": "active", "before": row[0]})
        number = (await local.post("/navigator/open", json={"workspace": "Lab", "new": "idea", "instead": "new-1"})).json()["ticket"]["number"]
        assert lab["store"].layout().active == ("new-1", *row), "nothing is replaced before the tab is there"
        made = (await local.post("/tabs/create", json={"ticket": number, "sectionId": "sec_idea", "instead": "new-1"})).json()
        assert made["created"] and made["tab"]["color"] == answer["color"]
        assert lab["store"].layout().active == (number, *row)
        # Chosen from another New intent: the ticket is on the bar already, so only that one goes.
        await local.post("/tabs/new-intent", json={})
        await local.post("/navigator/open", json={"existing": number, "instead": "new-1"})
        assert lab["store"].layout().active == (number, *row)
        refused = await local.post("/navigator/open", json={"existing": number, "instead": "ABC001"})
        assert refused.status_code == 409

    async def test_after_a_ticket_is_created_no_answer_invites_to_create_it_again(self, lab, local, monkeypatch):
        """The drive stalls between the creation and the reading for the answer."""
        real = service_module.navigator.create
        release = threading.Event()

        def create_then_stall(*args):
            ticket, held = real(*args), threading.Event()

            def stall():
                with model.disk_lock():
                    held.set()
                    release.wait(10)
            threading.Thread(target=stall, daemon=True).start()
            held.wait(5)
            monkeypatch.setattr(model, "LOCK_TIMEOUT_SECONDS", 0.1)
            return ticket
        monkeypatch.setattr(service_module.navigator, "create", create_then_stall)
        response = await local.post("/navigator/open", json={"workspace": "Desk", "new": "My Idea"})
        release.set()
        answer = response.json()
        assert response.status_code == 200 and answer["ticket"]["number"] == "ABC004"
        assert answer["ticket"]["name"] == "My Idea" and answer["tab"] is None and "couldn't be read again" in answer["errors"][0]
        assert not re.search("nothing was changed|try again", str(answer), re.I), "it would be created twice"

    @pytest.mark.skipif(os.name == "nt" or not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs file modes")
    async def test_a_layout_that_can_not_be_read_hides_no_number(self, lab, local):
        layout = lab["store"].root / "tabs.yaml"
        layout.chmod(0)
        try:
            new = await local.post("/navigator/open", json={"workspace": "Desk", "new": "My Idea"})
            tab = await local.post("/navigator/open", json={"existing": "ABC001"})
            plain = await local.post("/navigator/open", json={"existing": "ABC003"})
        finally:
            layout.chmod(0o644)
        assert new.status_code == 200 and new.json()["ticket"]["number"] == "ABC004" and new.json()["tab"] is None
        assert plain.status_code == 200 and plain.json()["tab"] is None
        assert tab.status_code == 409 and "ABC001" in tab.json()["error"], "its tab is there, so it isn't called absent"

    @pytest.mark.parametrize("content", [b"", b"[]", '{"root_workspace_folders": ["@\u041b'.encode()[:-1]])
    async def test_settings_broken_after_the_work_is_done_undo_nothing(self, lab, local, monkeypatch, content):
        """A cloud drive can show a half-written file between the write and the answer."""
        settings = get_duet_config_path() / "settings.json"
        whole, real_create, real_show = settings.read_bytes(), service_module.navigator.create, TabStore.show
        monkeypatch.setattr(service_module.navigator, "create",
                            lambda *args: (real_create(*args), settings.write_bytes(content))[0])
        new = await local.post("/navigator/open", json={"workspace": "Desk", "new": "My Idea"})
        settings.write_bytes(whole)
        assert new.status_code == 200 and new.json()["tab"] is None and new.json()["errors"]
        assert (new.json()["ticket"]["number"], new.json()["ticket"]["name"]) == ("ABC004", "My Idea")

        await local.post("/tabs/place", json={"tab": "ABC001", "to": "basket"})
        monkeypatch.setattr(TabStore, "show",
                            lambda self, number, instead=None: (real_show(self, number, instead), settings.write_bytes(content))[0])
        back = await local.post("/navigator/open", json={"existing": "ABC001"})
        settings.write_bytes(whole)
        assert back.status_code == 200 and back.json()["tab"]["place"] == "active"
        assert "couldn't be read again" in back.json()["tab"]["errors"][0]

    async def test_the_page_of_a_ticket_whose_code_the_registry_does_not_know_yet(self, lab, local):
        index = lab["root"] / "INDEX.md"
        index.write_text(index.read_text(encoding="utf-8").replace("ABC", "OTH"), encoding="utf-8")
        (lab["root"] / "work/ABC001_PlainThing").rename(lab["root"] / "work/OTH001_Fresh")
        await local.post("/tabs/create", json={"ticket": "OTH001", "sectionId": "sec_oth"})
        await local.post("/tabs/save-page", json={"ticket": "OTH001", "page": {"thread": "thr_new"}})
        wait_until(lambda: get_tabs_service()._pages.pending("OTH001") is None)
        assert read_page(lab["root"] / "work/OTH001_Fresh")[0] == {"thread": "thr_new"}

    async def test_a_code_the_registry_does_not_know_yet(self, lab, local):
        index = lab["root"] / "INDEX.md"
        index.write_text(index.read_text(encoding="utf-8").replace("ABC", "OTH"), encoding="utf-8")
        refused = await local.post("/navigator/open", json={"workspace": "Lab", "new": "fresh"})
        assert refused.status_code == 409 and "Run `scan`" in refused.json()["error"], "a new ticket waits for the scan"
        (lab["root"] / "backlog/ABC003_Later").rename(lab["root"] / "work/OTH001_Fresh")
        opened = (await local.post("/navigator/open", json={"existing": "OTH001"})).json()
        assert (opened["ticket"]["number"], opened["tab"], opened["errors"]) == ("OTH001", None, [])
        created = await local.post("/tabs/create", json={"ticket": "OTH001", "sectionId": "sec_oth"})
        assert created.status_code == 200 and created.json()["tab"]["name"] == "Fresh"

    async def test_a_waiting_page_hides_only_the_front_page(self, lab, local, monkeypatch):
        file, a = lab["root"] / "work/ABC001_PlainThing" / PAGES_FILE, {"file": "@Lab/a.md"}
        file.write_text(render_pages(Pages({"thread": "thr_old"}, (a,))), encoding="utf-8")
        release = threading.Event()
        monkeypatch.setattr(PageWriter, "_update", lambda *args, **kwargs: release.wait(5) and Pages())
        await local.post("/tabs/save-page", json={"ticket": "ABC001", "page": {"thread": "thr_new"}})
        tab = (await listed(local))["ABC001"]
        assert (tab["page"], tab["open"], tab["errors"]) == ({"thread": "thr_new"}, [a], [])
        file.write_text("open: [\n", encoding="utf-8")
        tab = (await listed(local))["ABC001"]
        assert tab["page"] == {"thread": "thr_new"} and tab["open"] == [] and "invalid YAML" in tab["errors"][0]
        release.set()

    async def test_a_page_is_kept_open_and_closed(self, lab, local):
        a, b = {"file": "@Lab/a.md"}, {"file": "@Desk"}
        assert (await local.post("/tabs/open-page", json={"ticket": "ABC001", "page": a})).json() == {"open": [a]}
        await local.post("/tabs/save-page", json={"ticket": "ABC001", "page": {"thread": "thr_new"}})
        assert (await local.post("/tabs/open-page", json={"ticket": "ABC001", "page": b})).json() == {"open": [a, b]}
        wait_until(lambda: get_tabs_service()._pages.pending("ABC001") is None)
        tab = (await listed(local))["ABC001"]
        assert (tab["page"], tab["open"]) == ({"thread": "thr_new"}, [a, b])
        assert (await local.post("/tabs/close-page", json={"ticket": "ABC001", "page": a})).json() == {"open": [b]}
        refused = await local.post("/tabs/open-page", json={"ticket": "ABC001", "page": {"thread": "thr_a"}})
        assert refused.status_code == 409 and "thread" in refused.json()["error"]
        assert (await local.post("/tabs/open-page", json={"ticket": "ABC003", "page": a})).status_code == 409, "no tab"

    async def test_a_search_page(self, lab, local):
        search = {"search": "s_abc123", "in": ["@Lab/work/ABC001_PlainThing", "@ABC001", "@Desk"], "query": "x"}
        kept = (await local.post("/tabs/open-page", json={"ticket": "ABC001", "page": search})).json()["open"]
        assert [row["in"] for row in kept] == [["@ABC001", "@Desk"]], "each place once, under its one address"
        await local.post("/tabs/save-page", json={"ticket": "ABC001", "page": {"search": "s_abc123"}})
        wait_until(lambda: get_tabs_service()._pages.pending("ABC001") is None)
        changed = {**search, "query": "y"}
        answer = (await local.post("/tabs/update-page", json={"ticket": "ABC001", "page": changed})).json()
        assert answer["open"][0]["query"] == "y"
        tab = (await listed(local))["ABC001"]
        assert tab["page"] == {"search": "s_abc123"} and tab["open"] == answer["open"]
        closed = (await local.post("/tabs/close-page", json={"ticket": "ABC001", "page": {"search": "s_abc123"}})).json()
        assert closed == {"open": [], "deleted": []}, "no report was there to delete"
        assert (await listed(local))["ABC001"]["page"] is None, "a closed search is no page to return to"
        late = await local.post("/tabs/update-page", json={"ticket": "ABC001", "page": changed})
        assert late.json() == {"open": []}, "and a late change doesn't open it again"
        refused = await local.post("/tabs/update-page", json={"ticket": "ABC001", "page": {"file": "@Lab/a.md"}})
        assert refused.status_code == 409

    async def test_a_closed_search_waiting_to_be_the_front_page(self, lab, local, monkeypatch):
        search = {"search": "s_abc123", "in": ["@Desk"]}
        await local.post("/tabs/open-page", json={"ticket": "ABC001", "page": search})
        await local.post("/tabs/close-page", json={"ticket": "ABC001", "page": {"search": "s_abc123"}})
        release = threading.Event()
        monkeypatch.setattr(PageWriter, "_update", lambda *args, **kwargs: release.wait(5) and Pages())
        await local.post("/tabs/save-page", json={"ticket": "ABC001", "page": {"search": "s_abc123"}})
        assert (await listed(local))["ABC001"]["page"] is None
        release.set()

    async def test_the_results_of_a_search_page(self, lab, local):
        search = {"search": "s_abc123", "in": ["@Desk"], "query": "x"}
        report = '---\nformat: "duet-search-results/1"\n---\n'
        refused = await local.post("/tabs/search-results", json={"ticket": "ABC001", "search": "s_abc123", "text": report})
        assert refused.status_code == 409
        await local.post("/tabs/open-page", json={"ticket": "ABC001", "page": search})
        kept = await local.post("/tabs/search-results", json={"ticket": "ABC001", "search": "s_abc123", "text": report})
        assert kept.json() == {"address": "@ABC001/searches/s_abc123.md"}
        assert (lab["root"] / "work/ABC001_PlainThing/searches/s_abc123.md").read_text(encoding="utf-8") == report

    async def test_the_folders_of_a_focus_ticket(self, lab, local, monkeypatch):
        home = lab["root"].parent
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
        answer = (await local.post("/focus/folders", json={"ticket": "ABC001"})).json()
        assert answer["errors"] == []
        assert [(row["kind"], row["address"]) for row in answer["folders"]] == [
            ("ticket", "@ABC001"), ("project", "@Lab"), ("project", "@Desk"),
            ("duet-data", "@DuetData"), ("user-data", "@UserData")]
        assert answer["folders"][0]["path"] == str(lab["root"] / "work/ABC001_PlainThing")
        assert answer["folders"][-1]["path"] == str(home)
        assert all(row["exists"] for row in answer["folders"])
        assert (await local.post("/focus/folders", json={"ticket": "ABC999"})).status_code == 409

    async def test_a_file_has_one_address(self, lab, local):
        (lab["root"] / "Desk" / "й.md").write_text("", encoding="utf-8")
        asked = ["@Lab/work/ABC001_PlainThing/INDEX.md", "@ABC001/INDEX.md", "@Lab/archive/202612/ABC002_Done",
                 "@Lab/Desk/и\u0306.md", "@Lab/work", "@Lab", "@Lab/work/ABC001_PlainThing/new/file.md", "@Nowhere/x"]
        found = (await local.post("/paths/resolve", json={"addresses": asked})).json()["paths"]
        assert [row.get("canonical") for row in found] == [
            "@ABC001/INDEX.md", "@ABC001/INDEX.md", "@ABC002", "@Desk/й.md", "@Lab/work", "@Lab",
            "@ABC001/new/file.md", None]
        assert found[0]["path"] == str(lab["root"] / "work/ABC001_PlainThing/INDEX.md")
        assert found[0]["root"] == str(lab["root"]) and found[1]["root"] == str(lab["root"] / "work/ABC001_PlainThing")
        assert (found[0]["exists"], found[6]["exists"], found[7]["code"]) == (True, False, "unknown_head")
        again = (await local.post("/paths/resolve", json={"addresses": [row["canonical"] for row in found[:7]]})).json()
        assert [Path(row["path"]).resolve() for row in again["paths"]] == [Path(row["path"]).resolve() for row in found[:7]]
        assert (await local.post("/paths/resolve", json={"addresses": "@Lab"})).status_code == 409

    async def test_a_file_outside_every_project_is_in_user_data(self, lab, local, monkeypatch):
        """`@UserData` is the person's home folder: the last address a file gets, after projects and DuetData."""
        data = get_duet_data_path()
        home = Path(os.path.commonpath([lab["root"], data]))
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
        (home / "Downloads").mkdir()
        (home / "Downloads" / "report.pdf").write_bytes(b"")
        inside_lab = (lab["root"] / "INDEX.md").relative_to(home).as_posix()
        inside_data = data.relative_to(home).as_posix()
        asked = ["@UserData/Downloads/report.pdf", "@UserData", f"@UserData/{inside_lab}",
                 f"@UserData/{inside_data}/data", "@UserData/../x"]
        found = (await local.post("/paths/resolve", json={"addresses": asked})).json()["paths"]
        assert [row.get("canonical") for row in found] == [
            "@UserData/Downloads/report.pdf", "@UserData", "@Lab/INDEX.md", "@DuetData/data", None]
        assert found[0]["path"] == str(home / "Downloads" / "report.pdf") and found[0]["root"] == str(home)
        assert found[4]["code"] == "dot_segment"

    async def test_only_a_folder_is_the_head_of_an_address(self, lab, local):
        (lab["root"] / "work" / "ABC009_notes.md").write_text("", encoding="utf-8")
        found = (await local.post("/paths/resolve", json={"addresses": ["@Lab/work/ABC009_notes.md"]})).json()["paths"]
        assert found[0]["canonical"] == "@Lab/work/ABC009_notes.md", "a file that only looks like a ticket"

    async def test_a_code_the_scan_does_not_have_gives_the_same_address_both_ways(self, lab, local):
        index = lab["root"] / "INDEX.md"
        index.write_text(index.read_text(encoding="utf-8").replace("ABC", "OTH"), encoding="utf-8")
        (lab["root"] / "work/ABC001_PlainThing").rename(lab["root"] / "work/OTH001_Fresh")
        for asked in (["@OTH001/Notepad.md", "@Lab/work/OTH001_Fresh/Notepad.md"],
                      ["@Lab/work/OTH001_Fresh/Notepad.md", "@OTH001/Notepad.md"]):
            found = (await local.post("/paths/resolve", json={"addresses": asked})).json()["paths"]
            assert [row["canonical"] for row in found] == ["@OTH001/Notepad.md", "@OTH001/Notepad.md"], asked

    async def test_the_one_address_leads_back_to_the_same_place(self, lab, local):
        hidden = lab["root"] / "archive/.backup/ABC001_Old"
        twin = lab["root"] / "backlog/ABC002_Again"
        for folder in (hidden, twin):
            folder.mkdir(parents=True)
            (folder / "INDEX.md").write_text("", encoding="utf-8")
        asked = ["@Lab/archive/.backup/ABC001_Old/INDEX.md", "@Lab/backlog/ABC002_Again/INDEX.md",
                 "@Lab/archive/202612/ABC002_Done/INDEX.md"]
        found = (await local.post("/paths/resolve", json={"addresses": asked})).json()["paths"]
        assert [row["canonical"] for row in found] == asked, "a copy the shelves skip, and a number two folders carry"

    async def test_a_page_is_kept_under_its_one_address(self, lab, local):
        walked = {"file": "@Lab/work/ABC001_PlainThing/INDEX.md"}
        kept = (await local.post("/tabs/open-page", json={"ticket": "ABC001", "page": walked})).json()
        assert kept == {"open": [{"file": "@ABC001/INDEX.md"}]}
        notepad = {"file": "@Lab/work/ABC001_PlainThing/Notepad.md"}
        assert (await local.post("/tabs/open-page", json={"ticket": "ABC001", "page": notepad})).json() == kept, \
            "the notepad is always open, whichever way it was reached"
        await local.post("/tabs/save-page", json={"ticket": "ABC001", "page": walked})
        wait_until(lambda: get_tabs_service()._pages.pending("ABC001") is None)
        (lab["root"] / "work/ABC001_PlainThing").rename(lab["root"] / "backlog/ABC001_PlainThing")
        tab = (await listed(local))["ABC001"]
        assert tab["page"] == {"file": "@ABC001/INDEX.md"} == tab["open"][0], "both outlive a move of the ticket"
        gone = {"file": "@Lab/work/ABC001_PlainThing/INDEX.md"}
        assert (await local.post("/tabs/close-page", json={"ticket": "ABC001", "page": gone})).status_code == 200
        # A row kept before its address had a shorter form closes under the address it has.
        stale = {"file": "@Lab/backlog/ABC001_PlainThing/a.md"}
        file = lab["root"] / "backlog/ABC001_PlainThing" / PAGES_FILE
        file.write_text(render_pages(Pages(open=(kept["open"][0], stale))), encoding="utf-8")
        assert (await local.post("/tabs/close-page", json={"ticket": "ABC001", "page": stale})).json() == kept
        assert (await local.post("/tabs/close-page", json={"ticket": "ABC001", "page": kept["open"][0]})).json() == {"open": []}

    async def test_a_ticket_is_prepared_once(self, lab, local):
        folder = lab["root"] / "work/ABC001_PlainThing"
        first = (await local.post("/tickets/prepare_ticket", json={"ticket": "ABC001"})).json()
        assert not first["is_error"] and "Created `@ABC001/Notepad.md`" in first["text"]
        assert (folder / "Notepad.md").read_text(encoding="utf-8") == "# ABC001 · Plain Thing · Notepad\n\n"
        (folder / "Notepad.md").write_text("mine\n", encoding="utf-8")
        again = (await local.post("/tickets/prepare_ticket", json={"ticket": "abc001"})).json()
        assert not again["is_error"] and "No changes." in again["text"]
        assert (folder / "Notepad.md").read_text(encoding="utf-8") == "mine\n", "the person's file is never touched"
        missing = (await local.post("/tickets/prepare_ticket", json={"ticket": "ABC999"})).json()
        assert missing["is_error"] and not (lab["root"] / "work/ABC999").exists()
        taken = lab["root"] / "archive/202612/ABC002_Done/Notepad.md"
        taken.mkdir()
        refused = (await local.post("/tickets/prepare_ticket", json={"ticket": "ABC002"})).json()
        assert refused["is_error"] and "is not a file" in refused["text"] and taken.is_dir()

    async def test_half_a_surrogate_pair_breaks_nothing(self, lab, local):
        (lab["store"].folder("ABC001") / "tab.yaml").write_text('sectionId: sec_ABC001\ncolor: "\\uD800"\n', encoding="utf-8")
        index = lab["root"] / "archive/202612/ABC002_Done/INDEX.md"
        index.write_text('---\nicon: "\\ud800"\n---\n', encoding="utf-8")
        found = await listed(local)
        # The fast YAML parser calls the escape an error of this file, the plain one reads it.
        assert len(found) == 3 and found["ABC001"]["color"] is None and found["ABCX01"]["errors"] == []

    async def test_a_ticket_sent_back_to_the_backlog_returns_to_work_with_its_tab(self, lab, local):
        await local.post("/tabs/place", json={"tab": "ABC001", "to": "basket"})
        (lab["root"] / "work/ABC001_PlainThing").rename(lab["root"] / "backlog/ABC001_PlainThing")
        response = await local.post("/navigator/open", json={"existing": "ABC001"})
        assert response.json()["tab"]["shelf"] == "work" and response.json()["tab"]["place"] == "active"

    @pytest.mark.skipif(os.name == "nt" or not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs file modes")
    async def test_a_ticket_that_can_not_be_taken_leaves_its_tab_in_the_basket(self, lab, local):
        await local.post("/tabs/place", json={"tab": "ABC001", "to": "basket"})
        (lab["root"] / "work/ABC001_PlainThing").rename(lab["root"] / "backlog/ABC001_PlainThing")
        (lab["root"] / "backlog").chmod(0o555)
        try:
            response = await local.post("/navigator/open", json={"existing": "ABC001"})
        finally:
            (lab["root"] / "backlog").chmod(0o755)
        assert response.status_code == 409 and lab["store"].layout().place("ABC001") == "basket"

    async def test_board_and_code(self, lab, local):
        board = (await local.post("/navigator/board", json={"workspace": "Desk"})).json()
        assert (board["code"], board["owner"]["name"]) == ("ABC", "Lab")
        assert [t["number"] for t in board["tickets"]] == ["ABC001", "ABCX01", "ABC003"]
        refused = await local.post("/navigator/assign-code", json={"workspace": "Desk", "own": "XYZ"})
        assert refused.status_code == 409 and "already has" in refused.json()["error"]

    @pytest.mark.parametrize("body", [
        {}, {"workspace": "Lab"}, {"existing": "ABC001", "workspace": "Lab"}, {"existing": 7},
        {"workspace": "Lab", "new": "x", "home": True}, {"existing": "ABC001", "new": "x"}])
    async def test_ambiguous_requests_to_open_are_refused(self, local, body):
        assert (await local.post("/navigator/open", json=body)).status_code == 409

    @pytest.mark.parametrize("headers, status", [
        ({"origin": "https://evil.example"}, 403), ({"origin": "http://127.0.0.1:3000"}, 403), ({"origin": "null"}, 403),
        ({"host": "evil.example"}, 403), ({"content-type": "text/plain"}, 400), ({}, 200)])
    async def test_only_json_from_this_machine(self, local, headers, status):
        content = '{"tab": "ABC001", "to": "pinned"}'
        response = await local.post("/tabs/place", content=content, headers={"content-type": "application/json", **headers})
        assert response.status_code == status

    async def test_a_caller_from_the_network_is_refused(self, lab):
        transport = ASGITransport(app=create_app(), client=("192.168.1.7", 5000))
        async with AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            assert (await client.get("/tabs")).status_code == 403

    @pytest.mark.parametrize("body", ["[]", "nope", '{"tab": "ABC001"}', '{"tab": "ABC001", "to": "active", "after": 1}'])
    async def test_malformed_bodies(self, local, body):
        response = await local.post("/tabs/place", content=body, headers={"content-type": "application/json"})
        assert response.status_code == 400

    async def test_no_agent_tool_knows_tabs(self):
        from mcp_handler import mcp
        assert not [tool.name for tool in await mcp.list_tools() if "tab" in tool.name or "navigator" in tool.name]


class TestBringBack:
    @pytest.fixture
    def agent(self, lab):
        bundle = lab["root"] / "instructions" / "helper"
        agent_file = bundle / "agents" / "Helper.md"
        agent_file.parent.mkdir(parents=True, exist_ok=True)
        agent_file.write_text("---\nname: Helper\nicon: 🤖\ndescription: Helper\n---\nversion one\n", encoding="utf-8")
        lab["service"].deploy_instructions("Helper", "ABC001")
        lab["store"].place("ABC001", "basket")
        return agent_file, lab["store"].folder("ABC001") / "Helper/.codex/duet-instructions.md"

    def test_agents_are_current_before_the_tab_is_on_the_bar(self, lab, agent, monkeypatch):
        agent_file, prompt = agent
        agent_file.write_text("---\nname: Helper\nicon: 🤖\ndescription: Helper\n---\nversion two\n", encoding="utf-8")
        lab["service"].deploy_instructions("Helper")
        assert "version one" in prompt.read_text(encoding="utf-8"), "the Basket is skipped"
        seen = []
        real = TabStore.show
        monkeypatch.setattr(TabStore, "show", lambda self, number, instead=None: (seen.append(prompt.read_text(encoding="utf-8")), real(self, number, instead))[1])
        assert get_tabs_service().bring_back("ABC001") == []
        assert "version two" in seen[0] and lab["store"].layout().active[-1] == "ABC001"

    def test_the_page_is_the_one_sent_while_the_agents_were_deployed(self, lab, agent, monkeypatch):
        service, real = get_tabs_service(), OrientationService._deploy_agent_to
        service.save_page("ABC001", {"thread": "thr_old"})

        def deploy(self, *args, **kwargs):
            service.save_page("ABC001", {"thread": "thr_new"})
            return real(self, *args, **kwargs)
        monkeypatch.setattr(OrientationService, "_deploy_agent_to", deploy)
        tab = service.open_ticket(existing="ABC001")["tab"]
        assert tab["place"] == "active" and tab["page"] == {"thread": "thr_new"}
        wait_until(lambda: service._pages.pending("ABC001") is None)

    def test_a_broken_agent_does_not_hold_the_tab_back(self, lab, agent):
        agent_file, _ = agent
        agent_file.write_text("---\nname: Helper\nicon: 🤖\ndescription: Helper\n---\n{{#open}} never closed\n", encoding="utf-8")
        errors = get_tabs_service().bring_back("ABC001")
        assert len(errors) == 1 and "Mustache" in errors[0]
        assert "ABC001" in lab["store"].layout().active

    def test_an_unreadable_agent_file_does_not_hold_the_tab_back(self, lab, agent):
        agent_file, _ = agent
        agent_file.write_bytes(b"\xff")
        errors = get_tabs_service().bring_back("ABC001")
        assert len(errors) == 1 and "Helper" in errors[0], "the reason names the agent"
        assert "ABC001" in lab["store"].layout().active

    def test_a_deploy_of_every_tab_does_not_miss_a_first_install(self, lab, agent, monkeypatch):
        """The agent has no folder in the tab until it has built, but its deploy already runs."""
        agent_file, _ = agent
        prompt = lab["store"].folder("ABC002") / "Helper/.codex/duet-instructions.md"
        base_prompt = lab["service"].agents_root / "Helper/.codex/duet-instructions.md"
        real, built, release = deploy_module.build_agent_environment, threading.Event(), threading.Event()

        def held(*args, **kwargs):
            result = real(*args, **kwargs)
            if not built.is_set():
                built.set()
                assert release.wait(10)
            return result
        monkeypatch.setattr(deploy_module, "build_agent_environment", held)
        first = threading.Thread(target=lab["service"].deploy_instructions, args=("Helper", "ABC002"))
        first.start()
        assert built.wait(10) and not prompt.exists()
        agent_file.write_text("---\nname: Helper\nicon: 🤖\ndescription: Helper\n---\nversion two\n", encoding="utf-8")
        general = threading.Thread(target=lab["service"].deploy_instructions, args=("Helper",))
        general.start()
        wait_until(lambda: "version two" in base_prompt.read_text(encoding="utf-8")
                   if base_prompt.exists() else False)
        release.set()
        first.join(10), general.join(10)
        assert "version two" in prompt.read_text(encoding="utf-8")

    def test_a_slow_tab_does_not_hold_up_the_others(self, lab, agent, monkeypatch):
        agent_file, _ = agent
        for number in ("ABC002", "ABCX01"):
            lab["service"].deploy_instructions("Helper", number)
        agent_file.write_text("---\nname: Helper\nicon: 🤖\ndescription: Helper\n---\nversion two\n", encoding="utf-8")
        prompts = {n: lab["store"].folder(n) / "Helper/.codex/duet-instructions.md" for n in ("ABC002", "ABCX01")}
        real, release = OrientationService._deploy_agent_to, threading.Event()

        def slow(self, agent_name, target, ticket=None):
            if ticket == "ABC002":
                assert release.wait(10)
            return real(self, agent_name, target, ticket)
        monkeypatch.setattr(OrientationService, "_deploy_agent_to", slow)
        worker = threading.Thread(target=lab["service"].deploy_instructions, args=("Helper",))
        worker.start()
        try:
            wait_until(lambda: "version two" in prompts["ABCX01"].read_text(encoding="utf-8"))
            assert "version one" in prompts["ABC002"].read_text(encoding="utf-8")
        finally:
            release.set()
            worker.join(10)
        assert "version two" in prompts["ABC002"].read_text(encoding="utf-8")

    def test_a_busy_tab_does_not_hold_up_the_others(self, lab, agent, monkeypatch):
        agent_file, _ = agent
        lab["service"].deploy_instructions("Helper", "ABC002")
        agent_file.write_text("---\nname: Helper\nicon: 🤖\ndescription: Helper\n---\nversion two\n", encoding="utf-8")
        monkeypatch.setattr(locks_module, "LOCK_TIMEOUT_SECONDS", 0.1)
        held, release = threading.Event(), threading.Event()

        def hold():
            with deploy_lock("ABC001"):
                held.set()
                release.wait(10)
        holder = threading.Thread(target=hold)
        holder.start()
        held.wait(5)
        try:
            with pytest.raises(AgentInstallError, match="ABC001.*still running"):
                lab["service"].deploy_instructions("Helper")
        finally:
            release.set()
            holder.join()
        assert "version two" in (lab["store"].folder("ABC002") / "Helper/.codex/duet-instructions.md").read_text(encoding="utf-8")

    def test_a_deploy_of_another_agent_concerns_nobody(self, lab, agent, monkeypatch):
        """The tab is busy, but this agent was never in it, and the tab itself is already on the bar."""
        monkeypatch.setattr(locks_module, "LOCK_TIMEOUT_SECONDS", 0.1)
        held, release = threading.Event(), threading.Event()

        def hold():
            with deploy_lock("ABC002", "Other"):
                held.set()
                release.wait(10)
        holder = threading.Thread(target=hold)
        holder.start()
        held.wait(5)
        try:
            assert lab["service"].deploy_instructions("Helper")["status"] == "ok"
            assert get_tabs_service().bring_back("ABC002") == []
        finally:
            release.set()
            holder.join()
        assert not (lab["store"].folder("ABC002") / "Helper").exists()

    def test_an_agent_removed_during_deploy_is_not_deployed_into_a_tab(self, lab, agent, monkeypatch):
        agent_file, _ = agent
        real = OrientationService._agent_folder

        def swap(store, ticket, name):
            agent_file.unlink()
            return real(store, ticket, name)
        monkeypatch.setattr(OrientationService, "_agent_folder", staticmethod(swap))
        with pytest.raises(AgentDeployError, match="unknown Duet agent 'Helper'"):
            lab["service"].deploy_instructions("Helper", "ABC002")
        assert not (lab["store"].folder("ABC002") / "Helper").exists()

    def test_a_deploy_of_every_tab_does_not_miss_one_on_its_way_back(self, lab, agent):
        """The general deploy waits for the tab and then finds it on the bar."""
        agent_file, prompt = agent
        done = threading.Event()

        def general():
            lab["service"].deploy_instructions("Helper")
            done.set()

        with deploy_lock("ABC001"):
            agent_file.write_text("---\nname: Helper\nicon: 🤖\ndescription: Helper\n---\nversion two\n", encoding="utf-8")
            worker = threading.Thread(target=general)
            worker.start()
            assert not done.wait(0.5), "it waits for this tab"
            lab["store"].show("ABC001")
        worker.join(10)
        assert done.is_set() and "version two" in prompt.read_text(encoding="utf-8")
