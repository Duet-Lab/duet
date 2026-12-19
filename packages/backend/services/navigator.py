"""The navigator's service: look at a workspace's tickets, give it a code, open a ticket.

Plain functions without HTTP. A function that can't do what it was asked raises
`TicketError`, and then nothing was changed, unless the message says otherwise.

- `board`: what a workspace shows and what can be done there; writes nothing.
- `assign_code`: write the `ticket-code` of a workspace that has none.
- `take`, `create`, `open_home`: the three ways to a focus ticket. Each returns
  the ticket as `model.ticket_record` describes one.

All of them block on the drive, which may be a cloud one: call them from a
worker thread. Locks: every check that decides a write runs under the same hold
of `disk_lock` as the write. The scan after a new code runs outside it.

Whose tickets a workspace works on is read from the disk. The registry may be
older, and the ticket service goes by it, so nothing is created or opened until
the two agree.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Callable
from contextlib import nullcontext
from pathlib import Path

import yaml

from config import ConfigError
from normalization import normalize_path
from scanner import IncompleteWalkError, find_workspace_folders, workspace_chain
from services.entities import EntitiesService
from services.manifest import (
    INDEX_FILENAME, INHERIT, RESERVED_TICKET_CODES, TICKET_CODE_FIELD, TICKET_CODE_RE,
    IndexHeader, Manifest, read_index_header, read_manifest, with_ticket_code,
)
from services.resolve_paths import WorkspaceRef
from services.tickets.branches import take_ticket, ticket_lock
from services.tickets.frontmatter import FieldError
from services.tickets.model import (
    Ticket, TicketEnv, TicketError, TicketOwner, disk_lock, find_workspace, load_owner,
    owners_with_codes, parse_number, ticket_record, tickets_workspace,
)
from services.tickets.naming import to_pascal_case
from services.tickets.workspaces import workspace_name
from services.tickets.writes import CreatedTicket, create_ticket, move_plain, write_index

logger = logging.getLogger("duet")

# `routine-type` of the routine that curates a business or a desk: its home ticket.
CURATION = "workspace-curation"
OPEN_SHELVES = ("work", "backlog")


def _check_strings(**arguments: object) -> None:
    """Refuse values of another type: the arguments come from JSON as they are."""
    for name, value in arguments.items():
        if not isinstance(value, str):
            raise TicketError(f"`{name}` must be a string; got {type(value).__name__}. Nothing "
                              f"was changed.")


# === Looking ===


def board(env: TicketEnv, workspace: str) -> dict:
    """What the navigator shows for a workspace: whose tickets it has and what can be done.

    Returns:
        `{workspace, owner, code, tickets, actions, inherit_from, scan_error}`:

        - `owner`: `{name, folder}` of the workspace whose shelves hold the
          tickets — itself, or for a desk the owner of its code; None without a code;
        - `code`: the owner's code, or None;
        - `tickets`: the owner's tickets in work, then in backlog, by number.
          Each is `ticket_record` plus `ticket_type`, `icon`, `description`,
          `parent` and `error` (why its `INDEX.md` can't be read, or None);
        - `actions`: with a code `new` and `home`, or nothing while there is a
          `scan_error`; without a code `own`, and `inherit` when a workspace
          above has a code of its own;
        - `inherit_from`: `{name, folder, code}` of that workspace, or None;
        - `scan_error`: None, or why nothing can be created here yet: the
          registry doesn't name this owner, and `assign_code` with the same owner
          or code only scans; or the owner is uncertain.

        The owner is found on disk, as the functions that write will check it. An
        uncertain one is the registry's.

    Raises:
        TicketError: the workspace or its declarations can't be read, or its
            `ticket-code` has to be fixed by hand.
    """
    _check_strings(workspace=workspace)
    ref = find_workspace(env.workspaces, workspace)
    manifest = _check_identity(ref)
    if _declared_code(Path(ref.folder)) is None:
        above = _nearest_owner(env, ref)
        return {"workspace": ref.name, "owner": None, "code": None, "tickets": [],
                "actions": ["own", "inherit"] if above else ["own"],
                "inherit_from": above, "scan_error": None}
    try:
        owner = _owner_on_disk(env, ref)
        scan_error = _registry_gap(env, ref, owner)
    except TicketError as error:
        # Uncertain is enough to look at the tickets, though not to write any.
        registered, code = tickets_workspace(env.workspaces, ref)
        owner = {"name": registered.name, "folder": str(registered.folder), "code": code}
        scan_error = str(error)
    _check_one_owner(env, owner)
    loaded = _load(ref, owner)
    tickets = sorted((t for t in loaded.tickets if t.shelf in OPEN_SHELVES),
                     key=lambda t: (OPEN_SHELVES.index(t.shelf), t.number))
    if scan_error:
        actions = []
    elif loaded.inherited_by and manifest.deploy_mode == "agent":
        # An agent's installation can't be one of a ticket's workspaces, so it has no home ticket.
        actions = ["new"]
    else:
        actions = ["new", "home"]
    return {"workspace": ref.name,
            "owner": {"name": owner["name"], "folder": owner["folder"]}, "code": owner["code"],
            "tickets": [_board_entry(t, env.repos) for t in tickets],
            "actions": actions, "inherit_from": None, "scan_error": scan_error}


def _board_entry(ticket: Ticket, repos: Path | None) -> dict:
    return {**ticket_record(ticket, repos), "ticket_type": ticket.ticket_type,
            "icon": ticket.frontmatter.get("icon"), "description": ticket.description,
            "parent": ticket.parent, "error": ticket.read_error}


# === Whose tickets a workspace works on ===


def _owner_on_disk(env: TicketEnv, ref: WorkspaceRef) -> dict | None:
    """`{name, folder, code}` of the owner as the next scan will see it; None without a code.

    Raises:
        TicketError: the owner is uncertain, because declarations on the way to it
            can't be read or are ambiguous, or a desk has no owner.
    """
    declared = _declared_code(Path(ref.folder))
    if declared is None:
        return None
    chain = _chain(ref)
    if declared != INHERIT:
        return {"name": ref.name, "folder": str(ref.folder), "code": declared}
    owner = _nearest_owner(env, ref, chain)
    if owner is None:
        raise TicketError(f"{ref.name} has `{TICKET_CODE_FIELD}: {INHERIT}`, but no workspace above "
                          f"it has a ticket code of its own. Nothing was changed.")
    return owner


def _registry_gap(env: TicketEnv, ref: WorkspaceRef, owner: dict) -> str | None:
    """Why tickets would not go to the owner on disk yet, or None if the registry agrees.

    The ticket service finds an owner through the registry. Until a scan has seen
    a change, it would put a ticket on the shelves of the previous owner.
    """
    try:
        registered = tickets_workspace(env.workspaces, ref)[0].name
    except TicketError:
        registered = None
    if registered != owner["name"]:
        return (f"on disk {ref.name} works on the tickets of {owner['name']} ({owner['code']}), but "
                f"the last scan found {registered or 'no owner'}. Run `scan`, then try again.")
    if env.scanned_codes is not None:
        desk = _place(ref.folder) != _place(owner["folder"])
        for name, code in ((ref.name, INHERIT if desk else owner["code"]), (owner["name"], owner["code"])):
            if env.scanned_codes.get(name) != code:
                return (f"`{TICKET_CODE_FIELD}: {code}` of {name} is on disk, but the last scan "
                        f"hasn't read it. Run `scan`, then try again.")
    return None


def _load(ref: WorkspaceRef, owner: dict) -> TicketOwner:
    loaded = load_owner(WorkspaceRef(owner["name"], Path(owner["folder"])), owner["code"])
    if _place(ref.folder) != _place(owner["folder"]):
        loaded.inherited_by = ref.name
    return loaded


def _confirmed_owner(env: TicketEnv, workspace: str) -> tuple[WorkspaceRef, TicketOwner]:
    """The chosen workspace and its owner, confirmed to be the ones a ticket will go to.

    Call under `disk_lock`, right before the write. The tickets are read first,
    which takes long on a cloud drive; the checks come after that.
    """
    ref = find_workspace(env.workspaces, workspace)
    owner = _owner_on_disk(env, ref)
    if owner is None:
        raise TicketError(f"{ref.name} has no tickets: it has no `{TICKET_CODE_FIELD}`. Nothing "
                          f"was changed. Assign it a code first.")
    loaded = _load(ref, owner)
    _check_identity(ref)
    if _owner_on_disk(env, ref) != owner:
        raise TicketError(f"whose tickets {ref.name} works on changed while they were being read. "
                          f"Nothing was changed. Try again.")
    _check_one_owner(env, owner)
    if gap := _registry_gap(env, ref, owner):
        raise TicketError(f"{gap} Nothing was changed.")
    return ref, loaded


# === Assigning a ticket code ===


def assign_code(read_env: Callable[[], TicketEnv], entities: EntitiesService, workspace: str,
                own: str = "", inherit: str = "") -> dict:
    """Give a workspace without a `ticket-code` a code of its own, or make it a desk.

    Pass exactly one: `own`, a free three-letter code, or `inherit`, the name of
    the workspace whose tickets it will work on, as the person saw it. Only a
    missing field is written; a code is never changed or removed here.

    `read_env` reads the registry as it is at the moment of the call. It is called
    again after the scan, so the answer describes what came of the assignment.

    Repeating a call that already wrote the code writes nothing and only scans.

    Returns:
        `board` of the workspace. If the scan failed, `scan_error` says why, the
        owner is still the one chosen here, and there are no `actions`.

    Raises:
        TicketError: refused, and nothing was changed; or the code was written
            but the board can't be read, and the message says so.
    """
    _check_strings(workspace=workspace, own=own, inherit=inherit)
    if bool(own) == bool(inherit):
        raise TicketError("pass either `own`, a ticket code, or `inherit`, the name of the "
                          "workspace whose tickets to use. Nothing was changed.")
    value = own or INHERIT
    if own:
        _check_code_form(own)
    env = read_env()
    ref = find_workspace(env.workspaces, workspace)
    index = Path(ref.folder) / INDEX_FILENAME
    with disk_lock():
        _check_identity(ref)
        chain = _chain(ref)
        header = _header(Path(ref.folder))
        if header is None:
            raise TicketError(f"`{index}` is missing or has no frontmatter, so there is no "
                              f"place for `{TICKET_CODE_FIELD}`. Nothing was changed.")
        if header.repeated:
            names = ", ".join(f"`{name}`" for name in sorted(header.repeated))
            raise TicketError(f"`{index}` has {names} more than once in its frontmatter. Ask "
                              f"the user to fix it. Nothing was changed.")
        if inherit:
            _check_still_nearest(env, ref, chain, inherit)
        current = _declared_code(Path(ref.folder))
        if current is None:
            if own:
                _check_own_code(ref, own)
            _write_code(ref, header, value)
        elif current != value:
            raise TicketError(f"{ref.name} already has `{TICKET_CODE_FIELD}: {current}`. The "
                              f"navigator only fills in a missing code. Nothing was changed.")
    scan_error = _scan_for(entities, index, value)
    try:
        seen = board(read_env(), ref.name)
        return {**seen, "scan_error": scan_error, "actions": []} if scan_error else seen
    except TicketError as error:
        raise TicketError(f"`{TICKET_CODE_FIELD}: {value}` is written to `{index}`, but its "
                          f"tickets can't be shown: {error}") from error


def _manifest(folder: Path) -> Manifest:
    errors: list[dict] = []
    manifest = read_manifest(folder, errors)
    if manifest is None:
        reason = errors[-1]["description"] if errors else f"no context.json at {folder}"
        raise TicketError(f"can't read the declarations of a workspace: {reason}. Nothing was "
                          f"changed.")
    return manifest


def _check_identity(ref: WorkspaceRef) -> Manifest:
    """Refuse if the folder no longer holds the workspace the person chose."""
    manifest = _manifest(Path(ref.folder))
    if not _is_named(ref, manifest.name):
        raise TicketError(f"the workspace at `{ref.folder}` is named {manifest.name}, not {ref.name} "
                          f"as in the registry. Nothing was changed. Run `scan` and choose again.")
    return manifest


def _is_named(ref: WorkspaceRef, name: str) -> bool:
    """Whether the registry's name of a workspace comes from this name in its `INDEX.md`.

    The scan registers the second workspace of one name as `Lab (1)`.
    """
    registered, name = normalize_path(ref.name), normalize_path(name)
    return registered == name or re.sub(r" \(\d+\)$", "", registered) == name


def _chain(ref: WorkspaceRef) -> list[Path]:
    """The workspace folders from this one up to its root, as they are on disk now."""
    try:
        chain = workspace_chain(Path(ref.folder))
    except (IncompleteWalkError, ConfigError) as error:
        raise TicketError(f"a scan wouldn't find {ref.name} where it was: {error}. Nothing was "
                          f"changed.") from error
    _manifest(chain[-1])  # Without it the scan passes over the whole root.
    return chain


def _header(folder: Path) -> IndexHeader | None:
    """The header of a workspace's `INDEX.md`, or a refusal if it doesn't say one thing."""
    index = folder / INDEX_FILENAME
    try:
        header = read_index_header(folder)
        if header and (twice := header.repeated & {"name", TICKET_CODE_FIELD}):
            raise ValueError(f"`{min(twice)}` is there more than once")
    except (OSError, ValueError) as error:
        raise TicketError(f"can't read the frontmatter of `{index}`: {error}. Nothing was "
                          f"changed. Ask the user to fix the file.") from error
    return header


def _declared_code(folder: Path) -> str | None:
    """`ticket-code` as the header has it: a code, `inherit`, or None if there is no field.

    A field with anything else in it is not a missing one. The registry drops
    such a value, but there is still a line in the file that someone wrote.
    """
    header = _header(folder)
    if header is None or TICKET_CODE_FIELD not in header.fields:
        return None
    value = header.fields[TICKET_CODE_FIELD]
    if value == INHERIT or _is_code(value):
        return value
    raise TicketError(f"`{TICKET_CODE_FIELD}` in `{folder / INDEX_FILENAME}` is {value!r}, which is "
                      f"neither three uppercase Latin letters in quotes nor `{INHERIT}`. Ask the "
                      f"user to fix or remove that line. Nothing was changed.")


def _is_code(value: object) -> bool:
    return isinstance(value, str) and TICKET_CODE_RE.fullmatch(value) is not None


def _check_code_form(code: str) -> None:
    if not _is_code(code):
        raise TicketError(f"`{code}` is not a ticket code. A code is three uppercase Latin "
                          f"letters. Nothing was changed.")
    if code in RESERVED_TICKET_CODES:
        raise TicketError(f"the code {code} can't be used: Windows doesn't create folders "
                          f"with this name. Nothing was changed.")


def _nearest_owner(env: TicketEnv, ref: WorkspaceRef, chain: list[Path] | None = None) -> dict | None:
    """`{name, folder, code}` of the nearest workspace above with a code of its own.

    Looks on disk, not in the registry: a workspace that appeared in between
    since the last scan becomes the nearest with the next one.

    Raises:
        TicketError: the declarations of a workspace on the way can't be read or
            are ambiguous. The scan passes over it now, but it may turn out to be
            the nearest.
    """
    for folder in (chain or _chain(ref))[1:]:
        manifest = _manifest(folder)
        code = _declared_code(folder)
        if _is_code(code):
            # `Lab (1)` from the registry, but never the name of a workspace that was here before.
            name = next((w.name for w in env.workspaces if _place(w.folder) == _place(folder)
                         and _is_named(w, manifest.name)), manifest.name)
            return {"name": name, "folder": str(folder), "code": code}
    return None


def _check_still_nearest(env: TicketEnv, ref: WorkspaceRef, chain: list[Path], named: str) -> None:
    wanted = normalize_path(named.strip().removeprefix("@"))
    nearest = _nearest_owner(env, ref, chain)
    if nearest is None:
        raise TicketError(f"no workspace above {ref.name} has a ticket code of its own. "
                          f"Nothing was changed.")
    name, code = nearest["name"], nearest["code"]
    if normalize_path(name) != wanted:
        raise TicketError(f"{ref.name} would inherit the tickets of {name} ({code}), not of "
                          f"{wanted}: {name} is the nearest workspace above it with a code of "
                          f"its own. Nothing was changed.")
    _check_one_owner(env, nearest)


def _check_one_owner(env: TicketEnv, owner: dict) -> None:
    others = [w.name for w, declared in owners_with_codes(env.workspaces)
              if declared == owner["code"] and _place(w.folder) != _place(owner["folder"])]
    if others:
        raise TicketError(f"the code {owner['code']} of {owner['name']} is also declared by "
                          f"{', '.join(others)}. Nothing was changed. Ask the user which one keeps it.")


def _check_own_code(ref: WorkspaceRef, code: str) -> None:
    """Refuse a code that is taken, or that would take desks away from their owner.

    Looks at every workspace on disk, not at the registry: the scan passes over
    what it can't read, and a taken code would then look free.
    """
    try:
        folders = find_workspace_folders()
    except (IncompleteWalkError, ConfigError) as error:
        raise TicketError(f"can't look through all workspaces, so it's unknown whether the code "
                          f"{code} is free: {error}. Nothing was changed. Try again once the "
                          f"folder is available.") from error
    names: dict[Path, str] = {}
    # What the headers say, and what of it counts now: the registry has no
    # workspace whose declarations can't be read.
    written: dict[Path, object] = {}
    registered: dict[Path, object] = {}
    for folder in folders:
        index = folder / INDEX_FILENAME
        try:
            header = read_index_header(folder)
            if header and TICKET_CODE_FIELD in header.repeated:
                raise ValueError(f"`{TICKET_CODE_FIELD}` is there more than once")
        except (OSError, ValueError) as error:
            raise TicketError(f"can't read the frontmatter of `{index}`, so it's unknown whether "
                              f"the code {code} is free: {error}. Nothing was changed.") from error
        fields = header.fields if header else {}
        names[_place(folder)] = str(fields.get("name") or folder.name)
        written[_place(folder)] = fields.get(TICKET_CODE_FIELD)
        if manifest := read_manifest(folder):
            registered[_place(folder)] = manifest.ticket_code

    place = _place(ref.folder)
    if place not in registered:
        raise TicketError(f"{ref.name} is no longer at `{ref.folder}`. Nothing was changed. Run "
                          f"`scan` and try again.")
    taken = [names[other] for other, declared in written.items() if declared == code]
    if taken:
        raise TicketError(f"the code {code} is taken by {', '.join(taken)}. Nothing was changed.")

    # The second look is at the tree with every broken manifest repaired: a desk
    # must not find itself with another owner then either.
    for codes, when in ((registered, ""), (written, " once every context.json can be read")):
        moved = _desks_taken_over(place, code, codes)
        if moved:
            desks = ", ".join(f"{names[desk]} (tickets of {names[owner]})"
                              for desk, owner in moved.items())
            raise TicketError(f"with a code of its own, {ref.name} would take over desks of another "
                              f"workspace{when}: {desks}. Nothing was changed. Ask the user what "
                              f"should become of them.")


def _desks_taken_over(place: Path, code: str, codes: dict[Path, object]) -> dict[Path, Path]:
    """Desks that have an owner now and would get another: desk -> the owner now."""
    def owner_of(desk: Path, codes: dict[Path, object]) -> Path | None:
        return next((above for above in desk.parents if _is_code(codes.get(above))), None)

    moved = {}
    for desk, declared in codes.items():
        owner = owner_of(desk, codes) if declared == INHERIT else None
        if owner and owner_of(desk, {**codes, place: code}) != owner:
            moved[desk] = owner
    return moved


def _place(folder: Path | str) -> Path:
    """A folder as a key: the disk may spell its name in NFD, the registry has NFC."""
    return Path(normalize_path(str(folder)))


def _write_code(ref: WorkspaceRef, header: IndexHeader, value: str) -> None:
    """Add the line to the file as it was checked, or refuse if it has changed since.

    Looking through all workspaces takes seconds, and the person or an agent may
    save this file meanwhile. Their text must not be replaced by the older one.
    """
    index = Path(ref.folder) / INDEX_FILENAME
    _check_identity(ref)
    now = _header(Path(ref.folder))
    if now is None or now.text != header.text:
        raise TicketError(f"`{index}` changed while it was being checked. Nothing was changed. "
                          f"Try again.")
    try:
        # Through a symlink, so that the link isn't replaced by a file.
        write_index(Path(os.path.realpath(index)), with_ticket_code(header, value))
    except (OSError, ValueError) as error:
        raise TicketError(f"couldn't write `{index}`: {error}. Nothing was changed.") from error


def _scan_for(entities: EntitiesService, index: Path, value: str) -> str | None:
    """Rescan and make sure the scan has read the new code. Returns what went wrong, or None.

    Never raises: the code is already written, and an error would say it isn't.
    """
    try:
        result = entities.run_scan(force=True)
        block = entities.index_frontmatters.get(normalize_path(os.path.realpath(index)))
        if block is not None and (yaml.safe_load(block) or {}).get(TICKET_CODE_FIELD) == value:
            return None
        paths = {str(index), str(index.with_name("context.json"))}
        reasons = [e["description"] for e in result["errors"] if e["path"] in paths]
        return "; ".join(reasons) or "the scan finished without finding this workspace"
    except Exception as error:
        logger.exception("The scan after assigning a ticket code failed")
        return str(error) or type(error).__name__


# === Opening a ticket ===


def take(env: TicketEnv, number: str) -> dict:
    """Open an existing ticket: one in the backlog goes to work, any other stays in place.

    Returns `ticket_record` of the ticket where it lies now.
    """
    _check_strings(number=number)
    return ticket_record(take_ticket(env, parse_number(number)), env.repos)


def create(env: TicketEnv, workspace: str, name: str) -> dict:
    """Create a project in work, without a parent. From a desk it lists that desk.

    Returns `ticket_record` of the new ticket. Not idempotent.
    """
    _check_strings(workspace=workspace, name=name)
    with disk_lock():
        ref, owner = _confirmed_owner(env, workspace)
        return ticket_record(_create(env, ref, owner, name).ticket, env.repos)


def _create(env: TicketEnv, ref: WorkspaceRef, owner: TicketOwner, name: str, **fields) -> CreatedTicket:
    """Create a ticket of the owner that has just been confirmed, or none.

    `create_ticket` looks for the owner itself, and to it a manifest that fails to
    be read looks like a workspace without a code: the search would go on upward,
    to another business. With the code it refuses instead.
    """
    return create_ticket(env, name, workspace=ref.name, code=owner.code, **fields)


def open_home(env: TicketEnv, workspace: str) -> dict:
    """Open the Curator of a business or a desk, creating it the first time.

    The Curator is a routine of the class `workspace-curation` on the owner's
    shelves, told apart by its own `additional-workspaces`: a business's has
    none, a desk's has that desk alone. Of several, the first by number in work
    is opened, otherwise the first in backlog, which goes to work.

    Returns `ticket_record` of the ticket.

    Raises:
        TicketError: the Curator is only in the archive, or a routine can't be
            read, so it's unknown whether it is the Curator.
    """
    _check_strings(workspace=workspace)
    locked = None
    while True:
        # The order of locks: a ticket's own, then `disk_lock`.
        with ticket_lock(locked) if locked else nullcontext(), disk_lock():
            owner, curator = _curator(env, workspace)
            if curator.shelf != "backlog":
                return ticket_record(curator, env.repos)
            if not curator.branches.active or curator.number == locked:
                # Chosen and moved under one hold, so it is still this workspace's Curator.
                move_plain(env, owner, curator, "work")
                return ticket_record(curator, env.repos)
        # Branch fields: a branch operation may be running. Wait for it and choose again.
        locked = curator.number


def _curator(env: TicketEnv, workspace: str) -> tuple[TicketOwner, Ticket]:
    """Choose the Curator of a workspace, or create it. Call under `disk_lock`."""
    ref, owner = _confirmed_owner(env, workspace)
    desk = ref.name if owner.inherited_by else None
    found = [t for shelf in OPEN_SHELVES for t in _curators(owner, shelf, desk)]
    if found:
        return owner, found[0]
    if closed := _curators(owner, "archive", desk):
        raise TicketError(
            f"the Curator of {ref.name}, {closed[0].title}, is in the archive. Nothing was "
            f'changed. Reopen it with `move_ticket(ticket="{closed[0].number}", to="work")` '
            f"and try again.")
    # The desk is named explicitly, so an agent's installation is refused instead
    # of getting a Curator that looks like the business's own.
    created = _create(env, ref, owner, to_pascal_case(ref.name) + "Curation",
                      ticket_type="routine", routine_type=CURATION,
                      additional_workspaces=[f"@{ref.name}"] if desk else None)
    return created.owner, created.ticket


def _curators(owner: TicketOwner, shelf: str, desk: str | None) -> list[Ticket]:
    """The Curators of the owner, or of one of its desks, on a shelf, by number.

    Raises:
        TicketError: a routine there can't be read. It may be the Curator, and
            "not found" would create a second one.
    """
    wanted = [normalize_path(desk)] if desk else []
    found = []
    for ticket in owner.tickets:
        if ticket.shelf != shelf or ticket.ticket_type != "routine":
            continue
        try:
            if ticket.read_error:
                raise FieldError(ticket.read_error)
            # Case doesn't matter, as in the Extension: a person may have typed the value.
            if (ticket.frontmatter.scalar_field("routine-type") or "").lower() != CURATION:
                continue
            own = ticket.own_additional_workspaces() or []
        except FieldError as error:
            raise TicketError(f"can't read `{ticket.index_path}` ({error}), so it's unknown "
                              f"whether {ticket.title} is the Curator. Nothing was changed. "
                              f"Ask the user to fix the file.") from error
        if [workspace_name(address) for address in own] == wanted:
            found.append(ticket)
    return found
