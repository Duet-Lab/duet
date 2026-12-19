"""Focus tabs on disk, `DuetData/intents/bb`.

```text
tabs.yaml                 pinned and active tabs, in their order on the bar
DUE/DUE102/tab.yaml       one tab: sectionId, color, paused
DUE/DUE102/<Agent>/       an agent's folder in this tab
```

- A tab's folder never moves: BB environments and client session history refer to
  its path. So where the tab is shown is recorded in `tabs.yaml`, not in the path.
- A tab that `tabs.yaml` doesn't list is in the Basket. Nothing else says so, and
  losing the file loses no tab.
- One replacement of `tabs.yaml` decides where a tab is. `paused` is written
  before a tab leaves the bar and cleared after it returns, and it means nothing
  while the tab is on the bar.

The lock here covers only these local files and is always held briefly. Ticket
folders lie on drives that can stall: never read them while holding it.
"""

from __future__ import annotations

import logging
import os
import re
import threading
from dataclasses import dataclass, replace
from datetime import date, datetime, time
from pathlib import Path

from fileio import replace_file
from services.resolve_paths import TICKET_NUMBER_RE
from services.tabs.colors import choose_color
from services.tabs.yaml_edit import YamlFileError, list_notes, load_mapping, set_key

logger = logging.getLogger(__name__)

LAYOUT_FILE = "tabs.yaml"
# An unreadable layout is kept here for the person, and its presence is the notice.
BAD_LAYOUT_FILE = "tabs.yaml.bad"
TAB_FILE = "tab.yaml"

PINNED, ACTIVE, BASKET = "pinned", "active", "basket"
EMPTY_LAYOUT = "pinned: []\nactive: []\n"

# Distinguishes "no preference" from `before=None`, the end of the row.
UNSET = object()

_lock = threading.RLock()


class TabError(Exception):
    """A request about tabs can't be carried out. The message says why."""


@dataclass(frozen=True)
class Layout:
    """The tabs on the bar. A tab in neither list is in the Basket."""

    pinned: tuple[str, ...] = ()
    active: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()

    def place(self, number: str) -> str:
        return PINNED if number in self.pinned else ACTIVE if number in self.active else BASKET


@dataclass(frozen=True)
class Tab:
    """`tab.yaml` as read. With an `error` the tab doesn't open and the file is left alone.

    What can be read is still here: a broken tab can name the section of another.
    """

    number: str
    section_id: str | None = None
    color: str | None = None
    paused: datetime | None = None
    error: str | None = None


@dataclass
class TabStore:
    root: Path

    # === Paths ===

    def folder(self, number: str) -> Path:
        """`DUE102` -> `<root>/DUE/DUE102`. `number` is a checked ticket number."""
        return self.root / number[:3] / number

    def agent_folder(self, number: str, agent: str) -> Path | None:
        """The folder an agent has in a tab, whether or not the tab is on the bar."""
        folder = self.folder(number) / agent
        return folder if folder.is_dir() and not folder.is_symlink() else None

    def agents(self, number: str) -> list[str]:
        """The agents that have a folder in a tab."""
        return sorted(entry.name for entry in self.folder(number).iterdir()
                      if entry.is_dir() and not entry.is_symlink() and not entry.name.startswith("."))

    def numbers(self) -> list[str]:
        """Every tab: a folder `<code>/<number>` with a `tab.yaml`."""
        found = []
        for code in _folders(self.root):
            if len(code) == 3:
                found += [number for number in _folders(self.root / code)
                          if TICKET_NUMBER_RE.fullmatch(number) and number[:3] == code
                          and self.exists(number)]
        return sorted(found)

    def exists(self, number: str) -> bool:
        return (self.folder(number) / TAB_FILE).is_file()

    # === Reading ===

    def read(self) -> tuple[Layout, list[Tab]]:
        """The bar and every tab, as of one moment."""
        with _lock:
            _, layout = self._layout()
            tabs = [self.tab(number) for number in self.numbers()]
        known = {tab.number for tab in tabs}
        missing = [n for n in (*layout.pinned, *layout.active) if n not in known]
        errors = [*layout.errors, *(f"{LAYOUT_FILE} lists {n}, but it has no tab folder" for n in missing)]
        return (Layout(tuple(n for n in layout.pinned if n in known),
                       tuple(n for n in layout.active if n in known), tuple(errors)), tabs)

    def layout(self) -> Layout:
        with _lock:
            return self._layout()[1]

    def tab(self, number: str) -> Tab:
        path = self.folder(number) / TAB_FILE
        try:
            data = load_mapping(path.read_bytes().decode("utf-8"))
        except (OSError, ValueError) as error:
            reason = "not valid UTF-8" if isinstance(error, UnicodeDecodeError) else str(error)
            return Tab(number, error=f"{path}: {reason}")
        section, color, paused, error = data.get("sectionId"), data.get("color"), None, None
        if not isinstance(section, str) or not section.strip():
            section, error = None, "`sectionId` is missing"
        if not isinstance(color, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
            color = None  # The tab opens without one and gets a new one when it joins the row.
        try:
            paused = _moment(data.get("paused"))
        except (ValueError, OverflowError):
            error = error or "`paused` must be a date and time"
        return Tab(number, section and section.strip(), color, paused, error and f"{path}: {error}")

    def _layout(self) -> tuple[str, Layout]:
        """The text of `tabs.yaml` and what it says. A file that makes no sense is set aside.

        A failed read is not such a file: it raises, and the layout stays where it is.
        """
        path, bad = self.root / LAYOUT_FILE, self.root / BAD_LAYOUT_FILE
        text, lists = EMPTY_LAYOUT, {PINNED: [], ACTIVE: []}
        errors = []
        try:
            raw = path.read_bytes()
        except FileNotFoundError:
            raw = None
        except OSError as error:
            raise TabError(f"couldn't read {path}: {error.strerror or error}") from error
        if raw is not None:
            try:
                text = raw.decode("utf-8")
                lists = _lists(load_mapping(text))
            except ValueError as error:
                logger.warning("Set aside an unreadable %s: %s", path, error)
                text = EMPTY_LAYOUT
                try:
                    os.replace(path, bad)
                except OSError as failure:
                    raise TabError(f"{path} is unreadable and couldn't be set aside: {failure}") from failure
        if bad.exists():
            errors.append(f"{LAYOUT_FILE} was unreadable, so its tabs went to the Basket. The old file "
                          f"is {bad}; delete it once you don't need it")
        pinned, active = [], []
        for number in lists[PINNED] + lists[ACTIVE]:
            if not isinstance(number, str) or not TICKET_NUMBER_RE.fullmatch(number):
                errors.append(f"{LAYOUT_FILE}: `{number}` is not a ticket number")
        for target, source in ((pinned, lists[PINNED]), (active, lists[ACTIVE])):
            for number in source:
                if (isinstance(number, str) and TICKET_NUMBER_RE.fullmatch(number)
                        and number not in pinned and number not in active):
                    target.append(number)
        return text, Layout(tuple(pinned), tuple(active), tuple(errors))

    # === Changes ===

    def place(self, number: str, to: str, before: object = UNSET) -> Layout:
        """Move a tab that is on the bar. A tab in the Basket stays there.

        So a drag that ends after another window paused the tab can't bring it
        back: only `show` does. A pin can't be paused either. `before` is the
        neighbor to stand in front of, or None for the end of the row. Without
        it a tab that is already in the row keeps its position.
        """
        with _lock:
            text, layout = self._layout()
            source = layout.place(number)
            if source == BASKET or (source == PINNED and to == BASKET):
                return layout
            if to == BASKET:
                try:
                    self._edit(number, "paused", datetime.now().astimezone().isoformat(timespec="seconds"))
                except OSError as error:
                    raise TabError(f"couldn't pause {number}: {error}. The tab stays on the bar") from error
                return self._write(text, layout, _without(layout, number))
            if source == to and (before is UNSET or before == number):
                return layout
            if to == ACTIVE and source == PINNED:
                self._refresh_color(number, layout)
            rest = _without(layout, number)
            row = list(getattr(rest, to))
            row.insert(row.index(before) if before in row else len(row), number)
            return self._write(text, layout, replace(rest, **{to: tuple(row)}))

    def show(self, number: str) -> Layout:
        """Bring a tab back from the Basket to the end of the active row."""
        with _lock:
            text, layout = self._layout()
            if layout.place(number) == BASKET:
                self._refresh_color(number, layout)
                layout = self._write(text, layout, replace(layout, active=(*layout.active, number)))
            try:
                self._edit(number, "paused", None)
            except OSError as error:
                # The tab is already on the bar, where the field means nothing.
                logger.warning("Couldn't clear `paused` of %s: %s", number, error)
            return layout

    def create(self, number: str, section_id: str) -> bool:
        """Create a tab at the end of the active row. An existing one is left as it is: False."""
        with _lock:
            if self.exists(number):
                return False
            _, layout = self._layout()
            folder = self.folder(number)
            color = choose_color(self._colors(layout))
            try:
                folder.mkdir(parents=True, exist_ok=True)
                replace_file(folder / TAB_FILE, f'sectionId: {section_id}\ncolor: "{color}"\n')
            except OSError as error:
                raise TabError(f"couldn't create the tab of {number}: {error}") from error
            self.show(number)
            return True

    def _colors(self, layout: Layout, but: str | None = None) -> list[str | None]:
        """The colors on the bar. A pin shows its own when it is selected, so it counts too."""
        return [self.tab(number).color for number in (*layout.pinned, *layout.active) if number != but]

    def _refresh_color(self, number: str, layout: Layout) -> None:
        """Give a tab that joins the row a new color if its own is taken or missing."""
        taken = [color.lower() for color in self._colors(layout, but=number) if color]
        color = self.tab(number).color
        if color is None or color.lower() in taken:
            try:
                self._edit(number, "color", choose_color(taken))
            except OSError as error:
                logger.warning("Couldn't give %s a color: %s", number, error)

    def _edit(self, number: str, key: str, value: str | None) -> None:
        """Change one key of `tab.yaml`. A file with an error is never rewritten."""
        path = self.folder(number) / TAB_FILE
        if self.tab(number).error:
            return
        try:
            text = path.read_bytes().decode("utf-8")
            edited = set_key(text, key, value)
            if edited != text:
                replace_file(path, edited)
        except YamlFileError as error:
            logger.warning("Left %s as it is: %s", path, error)

    def _write(self, text: str, old: Layout, new: Layout) -> Layout:
        path, notes = self.root / LAYOUT_FILE, list_notes(text)
        try:
            for key in (PINNED, ACTIVE):
                if getattr(old, key) != getattr(new, key):
                    text = set_key(text, key, list(getattr(new, key)), notes)
            replace_file(path, text)
        except (OSError, YamlFileError) as error:
            raise TabError(f"couldn't change {path}: {error}. The tab stays where it was") from error
        return new


def _without(layout: Layout, number: str) -> Layout:
    return replace(layout, pinned=tuple(n for n in layout.pinned if n != number),
                   active=tuple(n for n in layout.active if n != number))


def _folders(folder: Path) -> list[str]:
    try:
        with os.scandir(folder) as entries:
            return [e.name for e in entries if e.is_dir(follow_symlinks=False)]
    except FileNotFoundError:
        return []


def _lists(data: dict) -> dict[str, list]:
    lists = {key: data.get(key) or [] for key in (PINNED, ACTIVE)}
    for key, value in lists.items():
        if not isinstance(value, list):
            raise YamlFileError(f"`{key}` must be a list")
    return lists


def _moment(value: object) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))  # Python 3.10 doesn't know `Z`.
    elif not isinstance(value, datetime) and isinstance(value, date):
        value = datetime.combine(value, time())
    if not isinstance(value, datetime):
        raise YamlFileError("`paused` must be a date and time")
    return value.astimezone()
