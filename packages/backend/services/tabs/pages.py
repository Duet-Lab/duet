"""The last page open in a tab, `bb-open-pages.yaml` in the ticket's folder.

The file is a list of pages, one for now: a document (`file`, an alpha path), a
website (`url` with an optional `scroll`) or a thread (`thread`). It belongs to
the ticket, so it is right on any computer.

The ticket's folder can be on a drive that stalls, or be moving to another shelf
at this very moment. So a page is accepted into memory at once and written by a
thread of its own, without the ticket lock. Until it is written, memory has the
page and the file doesn't. If Duet stops before that, the previous page stays.
"""

from __future__ import annotations

import json
import logging
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

import yaml

from fileio import replace_file
from services.at_paths import AtPathError, parse_at_path

logger = logging.getLogger(__name__)

PAGES_FILE = "bb-open-pages.yaml"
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
            parse_at_path(value)
        except AtPathError as error:
            raise PageError("`file` must be an alpha path, e.g. `@DuetLab/INDEX.md`") from error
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


def render_pages(page: dict) -> str:
    lines = [f"{key}: {value if key in ('scroll', 'thread') else json.dumps(value, ensure_ascii=False)}"
             for key, value in page.items()]
    return "- " + "\n  ".join(lines) + "\n"


def read_page(folder: Path) -> tuple[dict | None, str | None]:
    """The saved page of a ticket and, when the file can't be used, the reason."""
    path = folder / PAGES_FILE
    try:
        data = yaml.safe_load(path.read_bytes().decode("utf-8"))
        if not isinstance(data, list):
            raise PageError("expected a list of pages")
        return (check_page(data[0]) if data else None), None
    except FileNotFoundError:
        return None, None
    except (OSError, ValueError, yaml.YAMLError, RecursionError) as error:
        reason = error if isinstance(error, (OSError, PageError)) else "invalid YAML"
        return None, f"{path}: {reason}"


@dataclass
class _Pending:
    page: dict
    error: str | None = None
    changed: threading.Event = field(default_factory=threading.Event)


class PageWriter:
    """Holds the pages that aren't on disk yet and writes them, one thread per ticket.

    `locate` returns a ticket's folder as it is now, and raises `FileNotFoundError`
    while the ticket is on no shelf, which happens in the middle of a move.
    """

    def __init__(self, locate: Callable[[str], Path]):
        self._locate = locate
        self._lock = threading.Lock()
        self._pending: dict[str, _Pending] = {}

    def save(self, number: str, page: dict) -> None:
        """Accept a page and return at once. It replaces one that is still waiting."""
        with self._lock:
            waiting = self._pending.get(number)
            if waiting:
                waiting.page = page
                waiting.changed.set()
                return
            self._pending[number] = _Pending(page)
        threading.Thread(target=self._run, args=(number,), name=f"page-{number}", daemon=True).start()

    def pending(self, number: str) -> tuple[dict, str | None] | None:
        """The page still to be written and why the last attempt failed."""
        with self._lock:
            waiting = self._pending.get(number)
            return (waiting.page, waiting.error) if waiting else None

    def _run(self, number: str) -> None:
        attempt = 0
        while True:
            with self._lock:
                waiting = self._pending[number]
                page = waiting.page
                waiting.changed.clear()
            error = None
            try:
                self._write(number, page)
            except Exception as failure:  # A lost thread would leave the page pending forever.
                error = str(failure) or type(failure).__name__
                logger.warning("Couldn't save the last page of %s: %s", number, error)
            with self._lock:
                waiting.error = error
                if error is None and waiting.page == page:
                    del self._pending[number]
                    return
            if error is not None:
                waiting.changed.wait(RETRY_DELAYS_SECONDS[min(attempt, len(RETRY_DELAYS_SECONDS) - 1)])
                attempt += 1

    def _write(self, number: str, page: dict) -> None:
        """Write into the ticket's folder wherever it is, and never create that folder.

        A temporary file that moved along with the folder has the same name
        every time, so the next attempt overwrites it.
        """
        content = render_pages(page)
        for _ in range(MOVE_ATTEMPTS):
            try:
                path = self._locate(number) / PAGES_FILE
                if path.exists() and path.read_bytes() == content.encode("utf-8"):
                    path.with_name(f".{path.name}.tmp").unlink(missing_ok=True)
                else:
                    replace_file(path, content)
                return
            except FileNotFoundError as error:
                gone = error
        raise gone
