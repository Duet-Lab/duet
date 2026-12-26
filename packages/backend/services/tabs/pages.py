"""What is open in a tab, `bb-open-pages.yaml` in the ticket's folder.

The file has two keys. `open` lists the pages the person keeps open in the
sidebar, in the order of its rows: a document or a folder (`file`, an alpha
path) or a website (`url`). `front` is the page that stood in the main area
last: any of those, or a thread, with `scroll` for a website. Either key may be
missing. The file belongs to the ticket, so it is right on any computer.

The ticket's notepad is always open and is never written to `open`. A file of
the earlier form, a list of one page, is read as that page in `front`.

One process writes the file, and every write goes one way: under the lock of
the ticket's file, find the folder, read the file, change one key, replace the
file. The folder can be on a drive that stalls, or be moving to another shelf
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

from fileio import replace_file
from services.at_paths import AT_PREFIX, AtPathError, parse_at_path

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


class PageError(ValueError):
    """Not a page that can be saved or reopened."""


def check_page(raw: object) -> dict:
    """A page in its canonical form, or `PageError`."""
    if not isinstance(raw, dict):
        raise PageError("a page must be an object")
    kinds = [kind for kind in ("file", "url", "thread") if kind in raw]
    if len(kinds) != 1 or set(raw) - {*kinds, "scroll"} or ("scroll" in raw and kinds != ["url"]):
        raise PageError("a page has exactly one of `file`, `url`, or `thread`, and `scroll` only with `url`")
    kind = kinds[0]
    value = raw[kind]
    if not isinstance(value, str) or len(value) > MAX_ADDRESS_LENGTH or re.search(r"[\x00-\x1f\x7f\ud800-\udfff]", value):
        raise PageError(f"`{kind}` must be one line of text")
    if kind == "file":
        try:
            parsed = parse_at_path(value)
        except AtPathError as error:
            raise PageError("`file` must be an alpha path, e.g. `@DuetLab/INDEX.md`") from error
        # One spelling of an address: the same file must not be open twice.
        value = AT_PREFIX + parsed.head + (f"/{parsed.rest}" if parsed.rest else "")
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


def check_open_page(raw: object) -> dict:
    """A page that can be kept open in the sidebar, or `PageError`. A thread can't: BB keeps those."""
    page = check_page(raw)
    if "thread" in page:
        raise PageError("a thread can't be kept open here: its BB section keeps it")
    return page


@dataclass(frozen=True)
class Pages:
    """What the file says: the page in front and the pages kept open."""
    front: dict | None = None
    open: tuple[dict, ...] = ()


def is_notepad(page: dict, number: str) -> bool:
    """The ticket's own notepad, which is open by construction."""
    return page.get("file", "").casefold() == f"{AT_PREFIX}{number}/{NOTEPAD_FILE}".casefold()


def _page_lines(page: dict) -> list[str]:
    return [f"{key}: {value if key in ('scroll', 'thread') else json.dumps(value, ensure_ascii=False)}"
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
        if page not in kept and not is_notepad(page, number):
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


class _Busy(OSError):
    """Another write to the same file is still under way."""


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
        self._files: dict[str, threading.Lock] = {}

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
                known = page in pages.open or is_notepad(page, number)
                return pages if known else replace(pages, open=(*pages.open, page))
            return replace(pages, open=tuple(row for row in pages.open if row not in (page, as_asked)))
        try:
            return self._update(number, change, LOCK_TIMEOUT_SECONDS).open
        except _Busy as error:
            raise PageError("another write to this ticket's open pages is still running; "
                            "the drive may be stalled. Nothing was changed. Try again.") from error
        except OSError as error:
            raise PageError(f"couldn't write the open pages of {number}: {error}") from error

    def _run(self, number: str) -> None:
        attempt = 0
        while True:
            with self._lock:
                waiting = self._pending[number]
                page = waiting.page
                waiting.changed.clear()
            error, final = None, False
            try:
                front = self._canonical(page)
                self._update(number, lambda pages: replace(pages, front=front))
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
        with self._lock:
            file_lock = self._files.setdefault(number, threading.Lock())
        if not file_lock.acquire(timeout=timeout):
            raise _Busy()
        try:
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
        finally:
            file_lock.release()

    @staticmethod
    def _parse(path: Path, raw: bytes, number: str) -> Pages:
        try:
            return parse_pages(raw.decode("utf-8"), number)
        except PageError as error:
            raise PageError(f"{path}: {error}") from error
        except (ValueError, yaml.YAMLError, RecursionError) as error:
            raise PageError(f"{path}: invalid YAML") from error
