"""Tickets and their projects as they are on disk, and how to find them.

Three rules decide which project a ticket belongs to; the extension applies
the same ones:

- The **tickets project** of a project P: P itself when its `INDEX.md`
  gives a code of its own (`ticket-code: DUE`); with `ticket-code: inherit`
  (P is a desk), the nearest ancestor in the registry with a code of its own,
  never a desk or a project without a code in between (an error if there
  is none); with no `ticket-code`, P has no tickets.
- The **owner** of a ticket: the project on whose `work/`, `backlog/` or
  `archive/` shelf the ticket's folder lies, found here by the code of its
  number.
- The **additional projects** of a ticket: context beside its owner. They
  change neither ownership nor branch permissions. See `workspaces.py`.
"""

from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from duet import locks
from duet.core.services.manifest import INDEX_FILENAME as WORKSPACE_INDEX, INHERIT, read_manifest
from duet.core.services.resolve_paths import WorkspaceRef, TICKET_NUMBER_RE, list_ticket_folders
from duet.core.services.tickets.branch_info import BranchFields, block_lines, record_fields
from duet.core.services.tickets.frontmatter import FieldError, Frontmatter
from duet.core.services.tickets.naming import TICKET_TYPE_BY_LETTER

INDEX_FILENAME = "INDEX.md"
SHELVES = ("work", "backlog", "archive")

# Held while a workspace's ticket folders are being read and for the whole of every
# write. Without it, a read that overlaps a move can see the ticket in neither
# place, or in both, and report a missing or duplicated ticket that isn't.
# Reentrant because a write loads the tickets while holding it.
_disk_lock = threading.RLock()
# How long to wait for the lock. A read stalled on the drive keeps holding it,
# and without a deadline every later operation would queue behind it forever.
LOCK_TIMEOUT_SECONDS = 20


@contextmanager
def disk_lock():
    """Hold the disk lock, or fail with a clear error if it can't be had in time."""
    # Nested owner lookups must use the outer file handle, not lock a second time.
    start = time.monotonic()
    if not _disk_lock.acquire(timeout=LOCK_TIMEOUT_SECONDS):
        raise TicketStorageError("another ticket operation is still running; the drive may be "
                          "stalled. Nothing was changed. Try again.")
    try:
        remaining = max(0, LOCK_TIMEOUT_SECONDS - (time.monotonic() - start))
        with locks.resource("tickets.lock", remaining):
            yield
    except locks.LockAccessError as error:
        raise TicketStorageError(str(error)) from error
    except locks.Busy as error:
        raise TicketStorageError(f"{error} Check the ticket before retrying.") from error
    finally:
        _disk_lock.release()


# Held while a ticket's folder moves, with the write and the rollback that go with
# the move, and while Duet writes a file into the folder that depends on where it
# is: a write into the folder never lands between a move and its rollback. Per
# ticket, unlike `disk_lock`. A plain move takes it inside `disk_lock` and waits at
# most MOVE_FOLDER_WAIT_SECONDS; a move with branches takes it before it removes
# anything and holds it until the move is written, taking `disk_lock` inside.
# The bounded wait keeps the two orders from blocking each other. Reentrant, so
# the move inside a held lock takes it again.
_folder_locks: dict[str, threading.RLock] = {}
_folder_locks_guard = threading.Lock()
# How long a move waits for a write into the ticket's folder. The move already holds
# `disk_lock`, so a long wait here would hold up every other ticket operation too; a
# write that takes longer means a stalled drive, and the move fails with a clear error.
MOVE_FOLDER_WAIT_SECONDS = 2


@contextmanager
def folder_lock(number: str, timeout: float = LOCK_TIMEOUT_SECONDS):
    """Hold the lock of ticket `number`'s folder. Raises `FolderBusy` after `timeout` seconds; -1 waits."""
    with _folder_locks_guard:
        lock = _folder_locks.setdefault(number, threading.RLock())
    start = time.monotonic()
    if not lock.acquire(timeout=timeout):
        raise FolderBusy(f"another write into the folder of {number} is still running; the drive "
                         f"may be stalled. Nothing was changed. Try again.")
    try:
        remaining = -1 if timeout < 0 else max(0, timeout - (time.monotonic() - start))
        with locks.resource(f"ticket-folder-{number}.lock", remaining):
            yield
    except locks.Busy as error:
        raise FolderBusy(f"{error} Check the ticket before retrying.") from error
    finally:
        lock.release()


class TicketError(Exception):
    """An operation can't be completed. The message says why and how to fix it."""


class TicketStorageError(TicketError):
    """The shelves could not be read as a whole."""


class FolderBusy(TicketStorageError):
    """Another write holds the ticket's folder longer than the caller waits."""


class TicketLookupError(TicketError):
    """A data error; orientation can report it without quoting disk contents."""

    def __init__(self, reason: str, message: str, owner: str | None = None):
        super().__init__(message)
        self.reason = reason
        self.owner = owner


@dataclass(frozen=True)
class TicketEnv:
    """What every ticket operation is given instead of reaching for globals.

    `workspaces` are the registered workspaces, `today` is the date in Duet's
    time zone, and `repos` is `DuetData/repos`, where the clones and the
    tickets' worktrees live (None if it doesn't exist yet). `scanned_codes` is
    each workspace's `ticket-code` as the last scan read it, by name; None when
    the caller doesn't say. The navigator compares it with the disk.
    """

    workspaces: list[WorkspaceRef]
    today: date
    repos: Path | None = None
    scanned_codes: dict[str, str | None] | None = None


@dataclass
class Ticket:
    number: str
    name: str            # Folder name without the number, e.g. `CoreProtocols`.
    folder: Path
    shelf: str           # "work", "backlog", or "archive".
    frontmatter: Frontmatter
    # Why INDEX.md couldn't be read, or None. An unreadable file is not an
    # empty one: its frontmatter is unknown, and it must never be overwritten.
    read_error: str | None = None
    # False if the folder has no INDEX.md at all. That is a valid ticket.
    has_index: bool = True
    # The folder of the workspace on whose shelves the ticket lies.
    owner: Path | None = None
    created_index: bool = False

    @property
    def ticket_type(self) -> str:
        letter = self.number[3] if self.number[3].isalpha() else ""
        return TICKET_TYPE_BY_LETTER.get(letter, "ticket")

    @property
    def is_group(self) -> bool:
        """Whether this ticket can be a parent (an initiative or a routine)."""
        return self.ticket_type in ("initiative", "routine")

    def own_additional_projects(self) -> list[str] | None:
        if not self.has_index:
            raise FieldError("Missing INDEX.md.")
        if self.read_error:
            raise FieldError("Cannot read INDEX.md.")
        return self.frontmatter.additional_projects()

    own_additional_workspaces = own_additional_projects

    def parent_number(self) -> str | None:
        raw = self.frontmatter.scalar_field("parent")
        if not raw:
            return None
        number = raw.removeprefix("@").partition("_")[0]
        return number if TICKET_NUMBER_RE.fullmatch(number) else raw

    @property
    def parent(self) -> str | None:
        try:
            return self.parent_number()
        except FieldError:
            return None

    @property
    def description(self) -> str | None:
        return self.frontmatter.get("description")

    @property
    def title(self) -> str:
        return f"{self.number} {self.name}" if self.name else self.number

    @property
    def index_path(self) -> Path:
        return self.folder / INDEX_FILENAME

    @property
    def branches(self) -> BranchFields:
        return BranchFields.of(self.frontmatter)


@dataclass
class TicketOwner:
    """A workspace with a ticket code of its own, and its tickets as loaded."""

    name: str
    code: str
    folder: Path
    tickets: list[Ticket]
    # The workspace that asked for these tickets through `ticket-code: inherit`.
    inherited_by: str | None = None

    def find(self, number: str) -> list[Ticket]:
        return [t for t in self.tickets if t.number == number]

    def children(self, number: str | None) -> list[Ticket]:
        """Return a parent's tickets, or the parentless projects if `number` is None.

        Tickets whose `INDEX.md` couldn't be read are never included, because
        their parent is unknown; see `unreadable`.
        """
        readable = [t for t in self.tickets if t.read_error is None]
        if number is None:
            return [t for t in readable if t.parent is None and not t.is_group]
        return [t for t in readable if t.parent == number]

    @property
    def unreadable(self) -> list[Ticket]:
        return [t for t in self.tickets if t.read_error is not None]


def _read_ticket(owner: Path, folder: Path, parts: list[str], name: str) -> Ticket:
    text, read_error, has_index = "", None, True
    try:
        # Decode the raw bytes: `read_text` would translate CRLF to LF, and the
        # file is later written back in full.
        text = (folder / INDEX_FILENAME).read_bytes().decode("utf-8")
    except FileNotFoundError:
        has_index = False
    except UnicodeDecodeError:
        read_error = "not valid UTF-8"
    except OSError as error:
        read_error = error.strerror or str(error)
    return Ticket(number=name[:6], name=name[7:], folder=folder, shelf=parts[0],
                  frontmatter=Frontmatter.parse(text), read_error=read_error,
                  has_index=has_index, owner=owner)


def load_owner(workspace: WorkspaceRef, code: str) -> TicketOwner:
    folder = Path(workspace.folder)
    with disk_lock():
        try:
            # Strict: a folder we can't list could hide tickets, and a partial list
            # must never be presented as the full one.
            found = list_ticket_folders(folder, strict=True)
        except OSError as error:
            raise TicketStorageError(
                f"couldn't read the ticket folders of {workspace.name}: {error}. The ticket "
                f"list would be incomplete, so nothing was done. Try again once the drive "
                f"is available."
            ) from error
        tickets = sorted((_read_ticket(folder, *item) for item in found),
                         key=lambda t: t.number)
    return TicketOwner(workspace.name, code, folder, tickets)


def load_owner_for_ticket(workspace: WorkspaceRef, code: str, number: str) -> TicketOwner:
    """Load only `number` and its `parent` chain after checking shelf-wide folder uniqueness."""
    folder = Path(workspace.folder)
    with disk_lock():
        try:
            found = list_ticket_folders(folder, strict=True)
        except OSError as error:
            raise TicketStorageError(
                f"couldn't read the ticket folders of {workspace.name}: {error}. The ticket "
                f"list would be incomplete, so nothing was done. Try again once the drive "
                f"is available."
            ) from error
        by_number: dict[str, list[tuple[Path, list[str], str]]] = {}
        for item in found:
            by_number.setdefault(item[2][:6], []).append(item)

        loaded: list[Ticket] = []
        seen: set[str] = set()
        queue = [number]
        while queue:
            current = queue.pop(0)
            if current in seen:
                continue
            seen.add(current)
            matches = [_read_ticket(folder, *item) for item in by_number.get(current, ())]
            loaded.extend(matches)
            if len(matches) == 1 and matches[0].parent:
                queue.append(matches[0].parent)
        tickets = sorted(loaded, key=lambda t: t.number)
    return TicketOwner(workspace.name, code, folder, tickets)


def ticket_code_of(workspace: WorkspaceRef) -> str | None:
    """`ticket-code` of a workspace as written (a code, `inherit`, or None), read live."""
    try:
        manifest = read_manifest(workspace.folder)
    except UnicodeError:
        return None
    return manifest.ticket_code if manifest else None


def owners_with_codes(workspaces: list[WorkspaceRef]) -> list[tuple[WorkspaceRef, str]]:
    """The workspaces with a ticket code of their own, read live from their `INDEX.md`."""
    out = []
    for workspace in workspaces:
        code = ticket_code_of(workspace)
        if code and code != INHERIT:
            out.append((workspace, code))
    return out


def available_codes_hint(workspaces: list[WorkspaceRef]) -> str:
    return _codes_hint(owners_with_codes(workspaces))


def _codes_hint(coded: list[tuple[WorkspaceRef, str]]) -> str:
    if not coded:
        return "No project has a ticket code yet."
    return "Projects with ticket codes: " + ", ".join(
        f"{workspace.name} ({code})" for workspace, code in coded) + "."


def find_project(workspaces: list[WorkspaceRef], name: str) -> WorkspaceRef:
    """A registered project by its exact name; `@` in front is allowed."""
    wanted = name.strip().removeprefix("@").strip()
    for workspace in workspaces:
        if workspace.name == wanted:
            return workspace
    raise TicketError(f"project {wanted} not found. {available_codes_hint(workspaces)}")


find_workspace = find_project


def tickets_project(workspaces: list[WorkspaceRef],
                    workspace: WorkspaceRef) -> tuple[WorkspaceRef, str]:
    """The project whose tickets `workspace` works on, and its code.

    Its own code makes it itself; `inherit` makes it the nearest ancestor in
    the registry with a code of its own; no `ticket-code` is an error, as is
    `inherit` with no such ancestor.
    """
    code = ticket_code_of(workspace)
    if code and code != INHERIT:
        return workspace, code
    index = Path(workspace.folder) / WORKSPACE_INDEX
    if code is None:
        raise TicketError(
            f"{workspace.name} has no tickets: the frontmatter of `{index}` has no "
            f"`ticket-code`. Add `ticket-code: ABC` for tickets of its own, or "
            f"`ticket-code: inherit` to work on the tickets of the project above it, "
            f"and try again.")
    by_name = {w.name: w for w in workspaces}
    seen = {workspace.name}
    current = workspace
    while current.parent and current.parent in by_name and current.parent not in seen:
        current = by_name[current.parent]
        seen.add(current.name)
        own = ticket_code_of(current)
        if own and own != INHERIT:
            return current, own
    raise TicketError(
        f"{workspace.name} has `ticket-code: inherit`, but no project above it has a "
        f"ticket code of its own. Give a project above it `ticket-code: ABC`, or give "
        f"{workspace.name} a code of its own in `{index}`.")


tickets_workspace = tickets_project


def resolve_owner(workspaces: list[WorkspaceRef], code: str = "",
                  project: str = "") -> TicketOwner:
    """Look up a ticket owner by its code, or by any project that works on its tickets.

    With `project`, the owner is that project's tickets project, and an
    inherited one remembers who asked (`inherited_by`). Given both, they must
    agree.
    """
    if project:
        ref = find_project(workspaces, project)
        owner_ref, owner_code = tickets_project(workspaces, ref)
        if code and code != owner_code:
            whose = (f"{ref.name}'s tickets are those of {owner_ref.name} ({owner_code})"
                     if owner_ref is not ref else f"{ref.name}'s code is {owner_code}")
            raise TicketError(f"ticket code {code} doesn't match project {ref.name}: "
                              f"{whose}. Pass only one of `code` and `project`.")
        owner_for_code(owners_with_codes(workspaces), owner_code)
        owner = load_owner(owner_ref, owner_code)
        if owner_ref is not ref:
            owner.inherited_by = ref.name
        return owner
    if code:
        return load_owner(owner_for_code(owners_with_codes(workspaces), code), code)
    raise TicketError(f"specify a project with `code` or `project`. "
                      f"{available_codes_hint(workspaces)}")


def owner_for_code(coded: list[tuple[WorkspaceRef, str]], code: str) -> WorkspaceRef:
    owners = [w for w, k in coded if k == code]
    if not owners:
        raise TicketLookupError("unknown_code", f"no project has ticket code {code}. "
                                f"{_codes_hint(coded)}")
    if len(owners) > 1:
        names = ", ".join(w.name for w in owners)
        raise TicketLookupError("duplicate_code",
                                f"ticket code {code} is declared by multiple projects: "
                                f"{names}. Remove it from all but one.")
    return owners[0]


def inherited_line(owner: TicketOwner) -> list[str]:
    """The line that says the listed tickets are inherited, or nothing."""
    if not owner.inherited_by:
        return []
    return [f"Tickets of {owner.name} ({owner.code}), inherited by {owner.inherited_by}.", ""]


def parse_number(raw: str) -> str:
    """Normalize a ticket number: `@due028` -> `DUE028`. Raises if it isn't one."""
    number = raw.strip().lstrip("@").upper()
    if TICKET_NUMBER_RE.fullmatch(number):
        return number
    parts = [part.strip() for part in raw.split(",")]
    if len(parts) > 1 and all(parts):
        as_list = ", ".join(f'"{part}"' for part in parts)
        raise TicketError(f"`{raw}` is not a valid ticket number. To look up several "
                          f"tickets, pass a list: [{as_list}].")
    raise TicketError(f"`{raw}` is not a valid ticket number. Expected the 3-letter "
                      f"ticket code followed by 3 characters, e.g. DUE009, DUEX01, "
                      f"or DUEA01.")


def find_ticket(owner: TicketOwner, number: str) -> Ticket:
    found = owner.find(number)
    if not found:
        raise TicketLookupError("missing", f"ticket {number} not found in {owner.name} "
                          f"(checked work, backlog, and archive).", owner.name)
    if len(found) > 1:
        listing = ", ".join(f"`{t.folder}`" for t in found)
        raise TicketLookupError("duplicate", f"multiple folders in {owner.name} use ticket number {number}: "
                          f"{listing}. This needs a human decision: ask the user which one "
                          f"to keep. Don't delete or renumber folders yourself.")
    return found[0]


def check_same_owner(workspaces: list[WorkspaceRef], owner: TicketOwner, number: str,
                     code: str, project: str) -> None:
    """Reject a `code` or `project` that contradicts the owner a number implies.

    A project agrees when its tickets are the owner's: the owner itself, or
    a project that inherits them.
    """
    if code and code != owner.code:
        raise TicketError(f"{number} doesn't match ticket code {code}. A ticket number "
                          f"already identifies its project; omit `code` and `project`.")
    if project:
        ref = find_project(workspaces, project)
        owner_ref, _ = tickets_project(workspaces, ref)
        if Path(owner_ref.folder) != owner.folder:
            raise TicketError(f"{number} belongs to {owner.name}, not to the tickets of "
                              f"{ref.name}. A ticket number already identifies its "
                              f"project; omit `code` and `project`.")


def allowed_projects(workspaces: list[WorkspaceRef],
                     owner_folder: Path) -> list[WorkspaceRef]:
    """The projects a ticket of this owner is tied to: the owner, then its desks.

    A desk is a project whose tickets project is the owner. A project
    nested in the owner with no code, or with a code of its own, is not one.
    """
    owner_folder = Path(owner_folder)
    owner = [w for w in workspaces if Path(w.folder) == owner_folder]
    desks = []
    for workspace in workspaces:
        if Path(workspace.folder) == owner_folder:
            continue
        try:
            found, _ = tickets_project(workspaces, workspace)
        except TicketError:
            continue
        if Path(found.folder) == owner_folder:
            desks.append(workspace)
    return owner + desks


allowed_workspaces = allowed_projects


def group_numbers(owner: TicketOwner) -> list[str]:
    """Return group numbers: programs, then routines, then any other parent in use."""
    own = {t.number for t in owner.tickets if t.is_group}
    referenced = {t.parent for t in owner.tickets if t.parent}
    rank = {"X": 0, "A": 1}
    return sorted(own | referenced, key=lambda n: (rank.get(n[3:4], 2), n))


def pluralize(count: int, word: str) -> str:
    if count == 1:
        return f"{count} {word}"
    return f"{count} {word}es" if word.endswith("s") else f"{count} {word}s"


def location_lines(ticket: Ticket, repos: Path | None) -> list[str]:
    """Where a ticket is now, an address that survives moves and renames, and its branches."""
    lines = [f"**Folder:** `{ticket.folder}`", "",
             f"**Index:** `@{ticket.number}/{INDEX_FILENAME}`"]
    branch = block_lines(ticket.number, ticket.branches, repos)
    return lines + ["", *branch] if branch else lines



# The tickets an operation looked up, created, moved, or edited, in order. The
# Markdown is for people and agents; a program calling over REST needs the
# number and the folder as data, without parsing text.
_affected: ContextVar[list[dict] | None] = ContextVar("affected_tickets", default=None)


@contextmanager
def collect_affected():
    """Collect the tickets the enclosed operation reports with `record`."""
    collected: list[dict] = []
    token = _affected.set(collected)
    try:
        yield collected
    finally:
        _affected.reset(token)


def ticket_record(ticket: Ticket, repos: Path | None) -> dict:
    """A ticket as data for a program, with its branches.

    `additional_projects` is the stored list, or None without one. A list that can't be
    read is None too: the ticket's card explains it, and a write that has
    already happened must not fail here.
    """
    try:
        additional = ticket.own_additional_projects()
    except FieldError:
        additional = None
    return {"number": ticket.number, "name": ticket.name,
            "shelf": ticket.shelf, "folder": str(ticket.folder),
            "owner": str(ticket.owner) if ticket.owner else None,
            "additional_projects": additional,
            **record_fields(ticket.number, ticket.branches, repos)}


def record(ticket: Ticket, repos: Path | None) -> None:
    """Report a ticket the current operation resolved or changed (`ticket_record`)."""
    collected = _affected.get()
    if collected is not None:
        collected.append(ticket_record(ticket, repos))
