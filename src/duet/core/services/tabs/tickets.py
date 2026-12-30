"""What a tab shows of its ticket: the name, the icon, the shelf, and the pages it keeps open.

None of it is stored with the tab. Only the tickets that have tabs, and their
parents, are read: the bar asks every couple of seconds, and a workspace can
hold hundreds of tickets.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from duet.core.services.resolve_paths import WorkspaceRef, list_ticket_folders
from duet.core.services.tabs.pages import read_pages
from duet.core.services.tickets.model import (
    Ticket, TicketEnv, TicketLookupError, TicketOwner, _read_ticket, disk_lock, find_ticket,
    owner_for_code,
)
from duet.core.services.tickets.naming import humanize_name
from duet.core.services.tickets.workspaces import WorkspaceDirectory, effective_workspaces

DEFAULT_ICON = "🧭"


@dataclass(frozen=True)
class TicketFacts:
    number: str
    name: str | None = None
    icon: str = DEFAULT_ICON
    shelf: str | None = None
    folder: Path | None = None
    # The page that stood in front last, as saved with the ticket.
    page: dict | None = None
    # The pages kept open in the sidebar, in its order. Empty when the file can't be read: `errors` says so.
    open: tuple[dict, ...] = ()
    errors: tuple[str, ...] = ()
    # The names of the projects it belongs to: its additional projects in their order, then its owner.
    projects: tuple[str, ...] = ()


class _Shelves(TicketOwner):
    """An owner whose tickets are read only when asked for by number."""

    def __init__(self, ref: WorkspaceRef, code: str):
        folder = Path(ref.folder)
        super().__init__(ref.name, code, folder, [])
        self.ref = ref
        self._items: dict[str, list[tuple]] = {}
        for item in list_ticket_folders(folder, strict=True):
            self._items.setdefault(item[2][:6], []).append(item)
        self._read: dict[str, list[Ticket]] = {}

    def find(self, number: str) -> list[Ticket]:
        if number not in self._read:
            self._read[number] = [_read_ticket(self.folder, *item) for item in self._items.get(number, [])]
        return self._read[number]


def read_tickets(env: TicketEnv, codes: list[tuple[WorkspaceRef, str]],
                 numbers: Iterable[str]) -> dict[str, TicketFacts]:
    """Read the tickets of tabs. A ticket that can't be found or read comes with the reason.

    `codes` says which workspace owns which tickets. Besides those, only the
    manifests of the workspaces the tickets name are read. Everything from the
    ticket's folder is read under one hold of the lock, or a move in between
    would leave a path that no longer has the file.

    Raises `TicketStorageError` if another ticket operation holds the lock too long.
    """
    directory = WorkspaceDirectory(env)
    facts: dict[str, TicketFacts] = {}
    shelves: dict[str, _Shelves | str] = {}
    with disk_lock():
        for number in numbers:
            code = number[:3]
            if code not in shelves:
                shelves[code] = _shelves(codes, code)
            owner = shelves[code]
            facts[number] = (TicketFacts(number, errors=(owner,)) if isinstance(owner, str)
                             else _facts(owner, number, directory))
    return facts


def _shelves(codes, code: str) -> _Shelves | str:
    try:
        ref = owner_for_code(codes, code)
        return _Shelves(ref, code)
    except TicketLookupError as error:
        return str(error)
    except OSError as error:
        return f"couldn't read the tickets with code {code}: {error}"


def _facts(owner: _Shelves, number: str, directory: WorkspaceDirectory) -> TicketFacts:
    try:
        ticket = find_ticket(owner, number)
    except TicketLookupError as error:
        return TicketFacts(number, errors=(str(error),))
    errors = []
    if ticket.read_error:
        errors.append(f"couldn't read {ticket.index_path}: {ticket.read_error}")
    root = owner.ref
    context = effective_workspaces(ticket, owner)
    if context.issue:
        errors.append(f"{context.issue.number}: {context.issue.message}")
    elif context.addresses:
        root, problem = directory.resolve(context.addresses[0])
        if problem:
            errors.append(f"{problem.rstrip('.')} {context.addresses[0]}")
            root = None
    pages, problem = read_pages(ticket.folder, number)
    if problem:
        errors.append(problem)
    return TicketFacts(number, _name(ticket), _icon(ticket, owner, root, directory), ticket.shelf,
                       ticket.folder, pages.front if pages else None, pages.open if pages else (),
                       tuple(errors), _projects(context.addresses or [], owner, directory))


def _projects(addresses: list[str], owner: _Shelves, directory: WorkspaceDirectory) -> tuple[str, ...]:
    """The projects at `addresses`, then the owner, each once. An address that leads nowhere is left out."""
    found = [ref for ref, problem in map(directory.resolve, addresses) if ref and not problem]
    return tuple(dict.fromkeys(ref.name for ref in [*found, owner.ref]))


def _name(ticket: Ticket) -> str | None:
    """The title heading without the number, else the folder name as words."""
    for line in ticket.frontmatter.body.split("\n"):
        if line.startswith("# "):
            title = re.sub(rf"^@?{ticket.number}\b[\s—–:·.-]*", "", line[2:].strip())
            if title:
                return title
            break
    return humanize_name(ticket.name) or None


def _icon(ticket: Ticket, owner: _Shelves, root: WorkspaceRef | None, directory: WorkspaceDirectory) -> str:
    """The ticket's icon, else its parent's, its first additional workspace's, or its owner's."""
    if icon := ticket.frontmatter.get("icon"):
        return icon
    parent = ticket.parent
    for item in (owner.find(parent) if parent else [])[:1]:
        if icon := item.frontmatter.get("icon"):
            return icon
    for ref in (root, owner.ref):
        manifest = directory.inspect(ref)[0] if ref else None
        if manifest and manifest.icon:
            return manifest.icon
    return DEFAULT_ICON
