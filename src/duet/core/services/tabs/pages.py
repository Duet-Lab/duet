"""What is open in a tab, `bb-open-pages.yaml` in the ticket's folder.

The file has two keys. `open` lists the pages the person keeps open in the
sidebar, in the order of its rows: a document or a folder (`file`, an alpha
path), a website (`url`), or a search (`search`, its ID, with the addresses it
looks in, the phrase, and the masks). `front` is the page that stood in the main
area last: any of those, or a thread, with `scroll` for a website. In `front` a
search is only its ID: its definition lives in `open`, and a search that is
closed is no page to return to. Either key may be missing. The file belongs to
the ticket, so it is right on any computer.

The ticket's notepad is always open and is never written to `open`. A file of
the earlier form, a list of one page, is read as that page in `front`.

One process writes the file, and every write goes one way: under the lock of
the ticket's folder, which Duet's own moves hold too, find the folder, read the
file, change one key, replace the file. The folder can be on a drive that stalls, or be moving to another shelf
at this very moment. So the front page is accepted into memory at once and
written by a thread of its own; until it is written, memory has the page and
the file doesn't, and if Duet stops before that, the previous page stays. A
change of `open` is the person's deliberate act: it returns once it is on disk.

A file that can't be read is never replaced: an unknown list is not an empty one.
"""

from __future__ import annotations

import json
import logging
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from urllib.parse import urlsplit

import yaml

from duet.core.fileio import replace_file, unlink_read_only
from duet.core.services.at_paths import AT_PREFIX, AtPathError, parse_at_path
from duet.core.services.tickets.model import FolderBusy, folder_lock

logger = logging.getLogger(__name__)

PAGES_FILE = "bb-open-pages.yaml"
NOTEPAD_FILE = "Notepad.md"
# How long a change of `open` waits for a write that is under way before it refuses.
LOCK_TIMEOUT_SECONDS = 20
MAX_ADDRESS_LENGTH = 8192
RETRY_DELAYS_SECONDS = (1, 2, 5, 15, 30, 60)
# How often a write chases a folder that keeps moving before it waits for a retry.
MOVE_ATTEMPTS = 20

_THREAD_RE = re.compile(r"thr_[A-Za-z0-9]+")
_SEARCH_ID_RE = re.compile(r"s_[a-z0-9]{6,32}")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f\ud800-\udfff]")
# The fields of a search after its ID, in the order they are written.
SEARCH_FIELDS = ("in", "query", "regex", "case", "word", "include", "exclude")
MAX_SEARCH_ADDRESSES = 50
MAX_MASKS = 50
MAX_MASK_LENGTH = 200
MAX_QUERY_LENGTH = 1000
# The results of a search: `searches/<id>.md` in the ticket's folder, written by the shell's plugin.
REPORTS_FOLDER = "searches"
REPORT_MARKER = '---\nformat: "duet-search-results/1"\n'
MAX_REPORT_BYTES = 16 * 1024 * 1024


class PageError(ValueError):
    """Not a page that can be saved or reopened."""


def check_page(raw: object) -> dict:
    """A page in its canonical form, or `PageError`. A search is only referred to here, by its ID."""
    if not isinstance(raw, dict):
        raise PageError("a page must be an object")
    if "search" in raw:
        if set(raw) != {"search"}:
            raise PageError("here a search is only its ID: `{search: s_...}`")
        return {"search": _search_id(raw["search"])}
    kinds = [kind for kind in ("file", "url", "thread") if kind in raw]
    if len(kinds) != 1 or set(raw) - {*kinds, "scroll"} or ("scroll" in raw and kinds != ["url"]):
        raise PageError("a page has exactly one of `file`, `url`, or `thread`, and `scroll` only with `url`")
    kind = kinds[0]
    value = raw[kind]
    if not isinstance(value, str) or len(value) > MAX_ADDRESS_LENGTH or _CONTROL_RE.search(value):
        raise PageError(f"`{kind}` must be one line of text")
    if kind == "file":
        value = _address(value, "`file`")
    elif kind == "thread" and not _THREAD_RE.fullmatch(value):
        raise PageError("`thread` must be a BB thread ID")
    elif kind == "url":
        try:
            parts = urlsplit(value)
        except ValueError as error:
            raise PageError("`url` is not a web address") from error
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise PageError("`url` must start with http:// or https://")
        if parts.username is not None or parts.password is not None:
            raise PageError("`url` must not contain a login")
    page: dict = {kind: value}
    if raw.get("scroll") is not None:
        scroll = raw["scroll"]
        if isinstance(scroll, bool) or not isinstance(scroll, (int, float)) or not 0 <= scroll < 1e9:
            raise PageError("`scroll` must be a distance in pixels")
        page["scroll"] = round(scroll)
    return page


def _address(value: str, what: str) -> str:
    """One spelling of an alpha path: the same file must not be open twice."""
    try:
        parsed = parse_at_path(value)
    except AtPathError as error:
        raise PageError(f"{what} must be an alpha path, e.g. `@DuetLab/INDEX.md`") from error
    return AT_PREFIX + parsed.head + (f"/{parsed.rest}" if parsed.rest else "")


def _search_id(value: object) -> str:
    if not isinstance(value, str) or not _SEARCH_ID_RE.fullmatch(value):
        raise PageError("`search` must be a search ID: `s_` and 6 to 32 lowercase letters or digits")
    return value


def _line(value: object, what: str, limit: int) -> str:
    if not isinstance(value, str) or len(value) > limit or _CONTROL_RE.search(value):
        raise PageError(f"{what} must be one line of text of at most {limit} characters")
    return value


def _masks(value: object, what: str) -> list[str]:
    if not isinstance(value, list) or len(value) > MAX_MASKS:
        raise PageError(f"`{what}` must be a list of at most {MAX_MASKS} masks")
    masks: list[str] = []
    for mask in value:
        mask = _line(mask, f"a mask in `{what}`", MAX_MASK_LENGTH).strip()
        if mask and mask not in masks:
            masks.append(mask)
    return masks


def check_search(raw: object) -> dict:
    """The definition of a search in its canonical form, or `PageError`.

    `in` is required; every other field has its default. The fields are written
    in one order, so the same search is always the same text.
    """
    if not isinstance(raw, dict) or "search" not in raw:
        raise PageError("a search must be an object with `search`")
    if unknown := set(raw) - {"search", *SEARCH_FIELDS}:
        raise PageError(f"a search has no {', '.join(f'`{key}`' for key in sorted(map(str, unknown)))}")
    places = raw.get("in")
    if not isinstance(places, list) or not 1 <= len(places) <= MAX_SEARCH_ADDRESSES:
        raise PageError(f"`in` must list 1 to {MAX_SEARCH_ADDRESSES} alpha paths")
    addresses: list[str] = []
    for place in places:
        address = _address(_line(place, "an address in `in`", MAX_ADDRESS_LENGTH), "an address in `in`")
        if address not in addresses:
            addresses.append(address)
    flags = {}
    for flag in ("regex", "case", "word"):
        value = raw.get(flag, False)
        if not isinstance(value, bool):
            raise PageError(f"`{flag}` must be true or false")
        flags[flag] = value
    return {
        "search": _search_id(raw["search"]), "in": addresses,
        "query": _line(raw.get("query", ""), "`query`", MAX_QUERY_LENGTH), **flags,
        "include": _masks(raw.get("include", []), "include"), "exclude": _masks(raw.get("exclude", []), "exclude"),
    }


def check_open_page(raw: object) -> dict:
    """A page that can be kept open in the sidebar, or `PageError`. A thread can't: BB keeps those.

    A search is kept open with its whole definition.
    """
    if isinstance(raw, dict) and "search" in raw:
        return check_search(raw)
    page = check_page(raw)
    if "thread" in page:
        raise PageError("a thread can't be kept open here: its BB section keeps it")
    return page


def same_page(a: dict, b: dict) -> bool:
    """Whether two pages are one row of the sidebar. A search is one by its ID, whatever it looks for."""
    if "search" in a or "search" in b:
        return a.get("search") == b.get("search")
    return a == b


@dataclass(frozen=True)
class Pages:
    """What the file says: the page in front and the pages kept open."""
    front: dict | None = None
    open: tuple[dict, ...] = ()


def is_notepad(page: dict, number: str) -> bool:
    """The ticket's own notepad, which is open by construction."""
    return page.get("file", "").casefold() == f"{AT_PREFIX}{number}/{NOTEPAD_FILE}".casefold()


def _page_lines(page: dict) -> list[str]:
    return [f"{key}: {value if key in ('scroll', 'thread', 'search') else json.dumps(value, ensure_ascii=False)}"
            for key, value in page.items()]


def render_pages(pages: Pages) -> str:
    lines = []
    if pages.front:
        lines += ["front:", *(f"  {line}" for line in _page_lines(pages.front))]
    if pages.open:
        lines.append("open:")
        for page in pages.open:
            first, *rest = _page_lines(page)
            lines += [f"  - {first}", *(f"    {line}" for line in rest)]
    return "\n".join(lines) + "\n" if lines else "open: []\n"


# The bar reads this file of every tab each couple of seconds, and the C parser is several times faster.
_Loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


def _load(text: str) -> object:
    """Parse YAML, refusing a key that is set twice: which of the two lists is open is anyone's guess."""
    def check(node: yaml.Node) -> None:
        if isinstance(node, yaml.MappingNode):
            keys = [key.value for key, _ in node.value if isinstance(key, yaml.ScalarNode)]
            for key in keys:
                if keys.count(key) > 1:
                    raise PageError(f"`{key}` is set twice")
            for _, value in node.value:
                check(value)
        elif isinstance(node, yaml.SequenceNode):
            for item in node.value:
                check(item)

    loader = _Loader(text)
    try:
        node = loader.get_single_node()
        if node is None:
            return None
        check(node)
        return loader.construct_document(node)
    finally:
        loader.dispose()


def parse_pages(text: str, number: str) -> Pages:
    """Read the file's text. Raises `PageError`, `yaml.YAMLError`, or `RecursionError` for one that can't be used."""
    data = _load(text)
    if data is None:
        return Pages()
    if isinstance(data, list):
        # The earlier form: a list of one page, the last one.
        return Pages(front=check_page(data[0]) if data else None)
    if not isinstance(data, dict) or set(data) - {"front", "open"}:
        raise PageError("expected `front` and `open`")
    front = check_page(data["front"]) if data.get("front") is not None else None
    listed = [] if data.get("open") is None else data["open"]
    if not isinstance(listed, list):
        raise PageError("`open` must be a list of pages")
    kept: list[dict] = []
    for page in map(check_open_page, listed):
        # Written by hand, a page may be there twice, and so may the notepad.
        if page in kept or is_notepad(page, number):
            continue
        if any(same_page(page, other) for other in kept):
            # Which of two searches under one ID is the right one is anyone's guess.
            raise PageError(f"search `{page['search']}` is defined twice")
        kept.append(page)
    return Pages(front, tuple(kept))


def read_pages(folder: Path, number: str) -> tuple[Pages | None, str | None]:
    """The pages of a ticket, or None and the reason when the file can't be used. No file is no pages."""
    path = folder / PAGES_FILE
    try:
        return parse_pages(path.read_bytes().decode("utf-8"), number), None
    except FileNotFoundError:
        return Pages(), None
    except (OSError, ValueError, yaml.YAMLError, RecursionError) as error:
        reason = error if isinstance(error, (OSError, PageError)) else "invalid YAML"
        return None, f"{path}: {reason}"


@dataclass
class _Pending:
    page: dict
    error: str | None = None
    changed: threading.Event = field(default_factory=threading.Event)


class PageWriter:
    """Writes the file of each ticket, and holds the front pages that aren't on disk yet.

    `locate` returns a ticket's folder as it is now, and raises `FileNotFoundError`
    while the ticket is on no shelf, which happens in the middle of a move.
    """

    def __init__(self, locate: Callable[[str], Path], canonical: Callable[[dict], dict] = lambda page: page):
        self._locate = locate
        # A page with the one address of its file. The front page is saved under it: the way
        # the person walked to a document goes through folders that a ticket leaves when it moves.
        self._canonical = canonical
        self._lock = threading.Lock()
        self._pending: dict[str, _Pending] = {}

    def save(self, number: str, page: dict) -> None:
        """Accept the front page and return at once. It replaces one that is still waiting."""
        with self._lock:
            waiting = self._pending.get(number)
            if waiting:
                waiting.page = page
                waiting.changed.set()
                return
            self._pending[number] = _Pending(page)
        threading.Thread(target=self._run, args=(number,), name=f"page-{number}", daemon=True).start()

    def pending(self, number: str) -> tuple[dict, str | None] | None:
        """The front page still to be written and why the last attempt failed."""
        with self._lock:
            waiting = self._pending.get(number)
            return (waiting.page, waiting.error) if waiting else None

    def set_open(self, number: str, page: dict, opened: bool, as_asked: dict | None = None) -> tuple[dict, ...]:
        """Keep a page open in the sidebar, or close it. Returns the list once it is on disk.

        Doing it again changes nothing, and neither does opening the notepad.
        `as_asked` is the same page under the address the shell sent: a row kept
        under an address that is no longer the one address of its file must
        still close.
        Raises `PageError` when the file can't be read or another write holds it too long.
        """
        def change(pages: Pages) -> Pages:
            if opened:
                # A search that is open already stays as it is: `update_search` changes it.
                known = any(same_page(page, row) for row in pages.open) or is_notepad(page, number)
                return pages if known else replace(pages, open=(*pages.open, page))
            gone = [page, *([as_asked] if as_asked else [])]
            return replace(pages, open=tuple(row for row in pages.open
                                             if not any(same_page(row, other) for other in gone)))
        return self._change_open(number, change)

    def update_search(self, number: str, search: dict) -> tuple[dict, ...]:
        """Change an open search in its place. Returns the list once it is on disk.

        A search that isn't open stays closed: a change that comes late, after the
        person closed the search, must not bring it back.
        Raises `PageError` like `set_open`.
        """
        def change(pages: Pages) -> Pages:
            return replace(pages, open=tuple(search if same_page(row, search) else row for row in pages.open))
        return self._change_open(number, change)

    def close_search(self, number: str, search: str) -> tuple[tuple[dict, ...], list[str], str | None]:
        """Close a search page and delete its report, unless the report itself is pinned in this ticket.

        Under the folder's lock: the open pages are read fresh, the list without the
        search is written, and only then the report is deleted. A search that wasn't
        open deletes nothing, so closing again never takes a report someone kept.
        Only a file that is this search's report is deleted: a plain file in a plain
        `searches` folder, starting with the report's marker and naming this search.
        Returns the open pages, the addresses deleted, and why a report that should
        have gone is still there. Raises `PageError` like `set_open`.
        """
        search = _search_id(search)
        address = f"{AT_PREFIX}{number}/{REPORTS_FOLDER}/{search}.md"
        seen: dict = {}

        def change(pages: Pages) -> Pages:
            seen["open"] = any(row.get("search") == search for row in pages.open)
            seen["pinned"] = any(row.get("file", "").casefold() == address.casefold() for row in pages.open)
            return replace(pages, open=tuple(row for row in pages.open if row.get("search") != search))

        try:
            with folder_lock(number, LOCK_TIMEOUT_SECONDS):
                opened = self._update(number, change, LOCK_TIMEOUT_SECONDS).open
                if not seen.get("open") or seen.get("pinned"):
                    return opened, [], None
                try:
                    deleted = _delete_report(self._locate(number), search)
                except OSError as error:
                    return opened, [], f"the search is closed, but its report wasn't deleted: {error}"
                return opened, [address] if deleted else [], None
        except FolderBusy as error:
            raise PageError("another write into this ticket's folder is still running; "
                            "the drive may be stalled. Nothing was changed. Try again.") from error
        except OSError as error:
            raise PageError(f"couldn't write the open pages of {number}: {error}") from error

    def write_report(self, number: str, search: str, text: str) -> str:
        """Replace the results of an open search, `searches/<id>.md` in the ticket's folder. Returns its address.

        The path is built here from the checked ID. Under the folder's lock the
        ticket is found again and the search must still be open: a run that ends
        after its page was closed leaves nothing behind. Only the `searches`
        folder is ever created, never the ticket's; one that leads out of the
        ticket's folder is refused. A failed write keeps the previous report.
        Raises `PageError`.
        """
        search = _search_id(search)
        data = text.encode("utf-8") if isinstance(text, str) else None
        if data is None or not text.startswith(REPORT_MARKER):
            raise PageError(f"a search report must start with {REPORT_MARKER!r}")
        if len(data) > MAX_REPORT_BYTES:
            raise PageError(f"the report is {len(data)} bytes; at most {MAX_REPORT_BYTES} are kept. Narrow the search.")
        try:
            with folder_lock(number, LOCK_TIMEOUT_SECONDS):
                for _ in range(MOVE_ATTEMPTS):
                    try:
                        folder = self._locate(number)
                    except FileNotFoundError as error:
                        gone = error
                        continue
                    try:
                        raw = (folder / PAGES_FILE).read_bytes()
                    except FileNotFoundError as error:
                        # No file in a folder that is there is no open pages; no folder is a move.
                        if not folder.is_dir():
                            gone = error
                            continue
                        raw = None
                    pages = Pages() if raw is None else self._parse(folder / PAGES_FILE, raw, number)
                    if not any(row.get("search") == search for row in pages.open):
                        raise PageError(f"search `{search}` isn't open in {number}; its results aren't kept")
                    reports = folder / REPORTS_FOLDER
                    if reports.is_symlink() or (reports.exists() and not reports.is_dir()):
                        raise PageError(f"{reports} is not a plain folder; the results aren't kept")
                    reports.mkdir(exist_ok=True)
                    if reports.resolve().parent != folder.resolve():
                        raise PageError(f"{reports} leads out of the ticket's folder; the results aren't kept")
                    replace_file(reports / f"{search}.md", text)
                    return f"{AT_PREFIX}{number}/{REPORTS_FOLDER}/{search}.md"
                raise gone
        except FolderBusy as error:
            raise PageError("another write into this ticket's folder is still running; "
                            "the drive may be stalled. Nothing was changed. Try again.") from error
        except FileNotFoundError as error:
            raise PageError(f"the folder of {number} isn't there: {error}") from error
        except OSError as error:
            raise PageError(f"couldn't write the results of {search}: {error}") from error

    def _change_open(self, number: str, change: Callable[[Pages], Pages]) -> tuple[dict, ...]:
        try:
            return self._update(number, change, LOCK_TIMEOUT_SECONDS).open
        except FolderBusy as error:
            raise PageError("another write into this ticket's folder is still running; "
                            "the drive may be stalled. Nothing was changed. Try again.") from error
        except OSError as error:
            raise PageError(f"couldn't write the open pages of {number}: {error}") from error

    def write_front(self, number: str, page: dict, timeout: float = LOCK_TIMEOUT_SECONDS) -> None:
        front = self._canonical(page)
        self._update(number, lambda pages: replace(pages, front=front), timeout)

    def _run(self, number: str) -> None:
        attempt = 0
        while True:
            with self._lock:
                waiting = self._pending[number]
                page = waiting.page
                waiting.changed.clear()
            error, final = None, False
            try:
                self.write_front(number, page, timeout=-1)
            except PageError as failure:
                # A file that can't be read stays as it is. Trying again wouldn't change that,
                # and the tab already shows why.
                error, final = str(failure), True
            except Exception as failure:  # A lost thread would leave the page pending forever.
                error = str(failure) or type(failure).__name__
            if error:
                logger.warning("Couldn't save the last page of %s: %s", number, error)
            with self._lock:
                waiting.error = error
                if final or (error is None and waiting.page == page):
                    del self._pending[number]
                    return
            if error is not None:
                waiting.changed.wait(RETRY_DELAYS_SECONDS[min(attempt, len(RETRY_DELAYS_SECONDS) - 1)])
                attempt += 1

    def _update(self, number: str, change: Callable[[Pages], Pages], timeout: float = -1) -> Pages:
        """Read the file, change it, and replace it, wherever the ticket's folder is now.

        The folder is never created. One that is gone has moved: then the file is
        looked for again and read again, because "no folder" is not "no file", and
        writing an empty list into the new place would lose what is open.
        A temporary file that moved along with the folder has the same name
        every time, so the next attempt overwrites it.
        """
        # The folder's lock keeps Duet's own moves out, a rollback included;
        # a move made outside Duet is what the attempts below are for.
        with folder_lock(number, timeout):
            for _ in range(MOVE_ATTEMPTS):
                try:
                    folder = self._locate(number)
                    path = folder / PAGES_FILE
                    try:
                        before = path.read_bytes()
                    except FileNotFoundError:
                        if not folder.is_dir():
                            raise
                        before = None
                    pages = Pages() if before is None else self._parse(path, before, number)
                    changed = change(pages)
                    content = render_pages(changed).encode("utf-8")
                    if changed == pages or before == content:
                        path.with_name(f".{path.name}.tmp").unlink(missing_ok=True)
                    else:
                        replace_file(path, content.decode("utf-8"))
                    return changed
                except FileNotFoundError as error:
                    gone = error
            raise gone

    @staticmethod
    def _parse(path: Path, raw: bytes, number: str) -> Pages:
        try:
            return parse_pages(raw.decode("utf-8"), number)
        except PageError as error:
            raise PageError(f"{path}: {error}") from error
        except (ValueError, yaml.YAMLError, RecursionError) as error:
            raise PageError(f"{path}: invalid YAML") from error


def _delete_report(folder: Path, search: str) -> bool:
    """Delete the report of `search` and its temporary file; True if the report was there.

    Anything in doubt stays: a `searches` that is a link or not a folder, an entry
    that is a link or not a file, a file that isn't a report or names another search.
    """
    reports = folder / REPORTS_FOLDER
    if reports.is_symlink() or not reports.is_dir():
        return False
    found = False
    for name in (f"{search}.md", f".{search}.md.tmp"):
        path = reports / name
        if path.is_symlink() or not path.is_file():
            continue
        with path.open("rb") as handle:
            head = handle.read(4096).decode("utf-8", errors="replace")
        if not head.startswith(REPORT_MARKER) or f'\nsearch: "{search}"\n' not in head:
            continue
        unlink_read_only(path, missing_ok=True)
        found = found or name.endswith(".md")
    return found
