"""The write side: `new_ticket`, `edit_ticket`, and the plain part of `move_ticket`.

`move_ticket` itself lives in `branches.py`, because a ticket with a branch
is moved by a different path; a ticket without one is moved here, by
`move_plain`, and the branch path reuses the checks and the move below.

Failure contract: an error means nothing changed. Each operation validates
everything first and writes `INDEX.md` atomically. A new ticket is put together
under a temporary name and appears in one rename. A folder move is rolled back
if the write that follows it fails. The one exception is a failed rollback, and
in that case the error message describes the exact state left on disk.
"""

from __future__ import annotations

import os
import re
import shutil
from contextlib import suppress
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from duet.core import hints
from duet.core.fileio import replace_over_read_only, unlink_read_only
from duet.core.services.resolve_paths import TICKET_NUMBER_RE, WorkspaceRef
from duet.core.services.tickets.frontmatter import ADDITIONAL_PROJECTS, FieldError, Frontmatter
from duet.core.services.tickets.workspaces import ProjectDirectory, checked_projects
from duet.core.services.tickets.model import (
    INDEX_FILENAME,
    Ticket,
    TicketEnv,
    TicketError,
    TicketOwner,
    available_codes_hint,
    check_same_owner,
    disk_lock,
    find_project,
    folder_lock,
    MOVE_FOLDER_WAIT_SECONDS,
    find_ticket,
    group_numbers,
    load_owner,
    location_lines,
    parse_number,
    pluralize,
    record,
    resolve_owner,
)
from duet.core.services.tickets.naming import (
    LETTER_BY_TICKET_TYPE, count_words, humanize_name, next_number, to_pascal_case,
)

# The folder name is also used as a workspace file name, so keep it short.
MAX_NAME_LENGTH = 100
# Keep descriptions short enough for ticket listings.
MAX_DESCRIPTION_LENGTH = 300

# Word rules (DUE039). Each rule is one constant used by the warning and the
# error alike, so the caller always reads the rule, never just a number.
# Words are counted by `naming.count_words`: what stands between spaces,
# one-character words left out.
NAME_RULE = "two words, three only when two can't name it"
NAME_WORD_LIMIT = 3
DESCRIPTION_RULE = ("the fewest words that carry what the ticket is for: 3 when "
                    "they do, 4 or 5 when they say it better")
DESCRIPTION_WORD_RULE = 5
DESCRIPTION_WORD_LIMIT = 7

_MANAGED_NOTE = "this tool only manages the frontmatter"
_ROUTINE_TYPE_RE = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")


# === Input validation ===


def _slugify(name: str) -> str:
    """Convert a name to its folder form. An empty name is allowed: a ticket can be just a number."""
    if not name.strip():
        return ""
    words = count_words(name)
    if words > NAME_WORD_LIMIT:
        raise TicketError(f'the name "{name.strip()}" has {words} words; a name is '
                          f"{NAME_RULE}. Put the rest in `description` or below the "
                          f"frontmatter in {INDEX_FILENAME}.")
    slug = to_pascal_case(name)
    if not slug:
        raise TicketError(f"the name `{name}` contains no letters or digits.")
    if len(slug) > MAX_NAME_LENGTH:
        raise TicketError(f"the name is too long: {len(slug)} characters as a folder name "
                          f"(`{slug[:30]}...`), and the limit is {MAX_NAME_LENGTH}.")
    return slug


def _name_note(name: str, slug: str) -> str:
    """Say what a name turned into, unless only the spaces between words were removed."""
    if slug == "".join(name.split()):
        return ""
    return f'the name "{name.strip()}" became the folder name {slug}'


def _one_line(value: str) -> str:
    """Collapse a value to a single line.

    Any run of whitespace becomes one space. That includes line breaks and
    U+2028, which pasted text often carries and which would otherwise start a
    new line in the frontmatter that reads as a different field.
    """
    return " ".join(value.split())


def _clean_routine_type(value: str) -> str:
    """Normalize a routine's class name: one line, lower case, words joined by hyphens.

    The value is a key that work skills and the extension match exactly
    (`project-curation`), so its shape is checked and its case is not left
    to the caller. An empty value clears the field.
    """
    text = _one_line(value).lower()
    if text and not _ROUTINE_TYPE_RE.fullmatch(text):
        raise TicketError(f'`routine_type` "{text}" is not a class name. Write lowercase '
                          f'words joined by hyphens, e.g. "project-curation".')
    return text


def _clean_description(value: str) -> tuple[str, str]:
    """Collapse a description to one line and apply the word rule.

    Returns the cleaned text and a warning line: empty within the rule, a
    `Note:` at 6 or 7 words. More than 7 words, or an overlong line, raises.
    """
    text = _one_line(value)
    words = count_words(text)
    if words > DESCRIPTION_WORD_LIMIT:
        raise TicketError(
            f"`description` has {words} words; the rule is {DESCRIPTION_RULE}, and "
            f"{DESCRIPTION_WORD_LIMIT} is the limit. The details belong below the "
            f"frontmatter in {INDEX_FILENAME}.")
    if len(text) > MAX_DESCRIPTION_LENGTH:
        raise TicketError(
            f"`description` is {len(text)} characters; the limit is {MAX_DESCRIPTION_LENGTH}. "
            f"Keep it to one line and put the details below the frontmatter in "
            f"{INDEX_FILENAME}.")
    if words > DESCRIPTION_WORD_RULE:
        return text, (f"Note: the description has {words} words; the rule is "
                      f"{DESCRIPTION_RULE}. If fewer words say it as well, set them "
                      f"with `{hints.edit()}`.")
    return text, ""


def _available_parents(owner: TicketOwner) -> str:
    """A sentence listing the tickets that can be a parent right now."""
    available = ", ".join(t.title for n in group_numbers(owner) for t in owner.find(n)
                          if t.is_group and t.shelf != "archive")
    if available:
        return f"Available parents in {owner.name}: {available}."
    return (f"{owner.name} has no initiatives or routines yet; create one with "
            f'`{hints.initiative(owner.code)}`.')


def _validate_parent(owner: TicketOwner, raw: str, child_ticket_type: str,
                     child: str = "") -> Ticket:
    """Return the parent ticket, or raise if it can't be a parent.

    A parent must be an open initiative or routine of the same owner, and only
    tasks can have one, so nesting is never more than one level deep.
    """
    if child_ticket_type in ("initiative", "routine"):
        article = "an" if child_ticket_type[0] in "aeiou" else "a"
        raise TicketError(f"{article} {child_ticket_type} can't have a parent. Only tasks can, and "
                          f"the parent must be an initiative or a routine.")
    number = parse_number(raw)
    if number[:3] != owner.code:
        raise TicketError(f"{number} is not a {owner.name} ticket: its code is {number[:3]}, "
                          f"not {owner.code}. {_available_parents(owner)}")
    if number == child:
        raise TicketError(f"{number} can't be its own parent.")
    if not owner.find(number):
        raise TicketError(f"ticket {number} not found in {owner.name} (checked work, backlog, "
                          f"and archive). {_available_parents(owner)}")
    parent = find_ticket(owner, number)
    if not parent.is_group:
        raise TicketError(f"{parent.title} is a task. A parent must be an initiative or "
                          f"a routine. {_available_parents(owner)}")
    if parent.shelf == "archive":
        raise TicketError(f"{parent.title} is closed. Reopen it with "
                          f'`{hints.reopen(number)}` or pick a '
                          f"different parent.")
    return parent


def require_editable(ticket: Ticket) -> None:
    """Refuse to modify a ticket whose `INDEX.md` we couldn't read.

    Writing back a file we never read would destroy its content.
    """
    if ticket.frontmatter.unclosed:
        raise TicketError(f"Unclosed frontmatter in `{ticket.index_path}`. Nothing was changed.")
    if ticket.read_error:
        raise TicketError(
            f"can't read `{ticket.index_path}` ({ticket.read_error}), so {ticket.title} "
            f"can't be changed safely. Nothing was changed. Ask the user to fix the file.")


# === Writing to disk ===


def write_index(path: Path, text: str) -> None:
    """Replace `INDEX.md` atomically, so a failed write never leaves a truncated file.

    Written as bytes so line endings go to disk exactly as they are in `text`.
    The new file keeps the permissions of the one it replaces.
    """
    temp = path.with_name(path.name + ".tmp")
    try:
        temp.write_bytes(text.encode("utf-8"))
        if path.exists():
            shutil.copymode(path, temp)
        replace_over_read_only(temp, path)
    except OSError:
        unlink_read_only(temp, missing_ok=True)
        raise


def write_frontmatter(ticket: Ticket) -> None:
    try:
        write_index(ticket.index_path, ticket.frontmatter.render())
        if not ticket.has_index:
            ticket.has_index = ticket.created_index = True
    except OSError as error:
        raise TicketError(f"couldn't write `{ticket.index_path}`: {error}. Nothing was "
                          f"changed. Try again once the drive is available.") from error


def move_folder_and_write(ticket: Ticket, target: Path) -> None:
    """Move a ticket's folder, then write its frontmatter, as one all-or-nothing step.

    If the write fails, the folder is moved back, so the caller sees a clean
    failure and can simply retry. If moving it back fails too, the error
    spells out what is on disk, because a retry alone won't repair it.
    """
    with folder_lock(ticket.number, MOVE_FOLDER_WAIT_SECONDS):
        source = ticket.folder
        _move_folder(ticket, target)
        try:
            write_index(ticket.index_path, ticket.frontmatter.render())
            if not ticket.has_index:
                ticket.has_index = ticket.created_index = True
        except OSError as error:
            try:
                target.rename(source)
            except OSError as rollback_error:
                raise TicketError(
                    f"{ticket.number} was left half-updated. Its folder is now `{target}`, but "
                    f"the new frontmatter couldn't be written ({error}) and the folder couldn't "
                    f"be moved back ({rollback_error}). Retrying won't fix this: tell the user "
                    f"that `{target / INDEX_FILENAME}` still has its old frontmatter.") from error
            ticket.folder = source
            raise TicketError(f"couldn't write `{target / INDEX_FILENAME}`: {error}. The folder "
                              f"was moved back, so nothing was changed. Try again once the "
                              f"drive is available.") from error


def _move_folder(ticket: Ticket, target: Path) -> None:
    try:
        ticket.folder.rename(target)
    except OSError as error:
        raise TicketError(f"couldn't move `{ticket.folder}` to `{target}`: {error}. Nothing "
                          f"was changed. Try again once the drive is available.") from error
    ticket.folder = target


def ensure_frontmatter(ticket: Ticket) -> None:
    """Give a ticket minimal frontmatter if it has none, so there's a place for new fields."""
    if ticket.frontmatter.present:
        return
    fm = ticket.frontmatter
    fm.present = True
    fm.lines = ["folder-type: ticket", f"ticket-type: {ticket.ticket_type}"]
    if fm.body and not fm.body.startswith("\n"):
        fm.body = "\n" + fm.body
    if not fm.body:
        fm.body = f"\n# {ticket.number} — {humanize_name(ticket.name)}\n"


def _created_index_note(ticket: Ticket) -> list[str]:
    """Tell the caller when a write had to create `INDEX.md`, so it isn't a surprise."""
    if not ticket.created_index:
        return []
    return ["", f"Created {INDEX_FILENAME}: {ticket.number} had none. It has only the "
                f"frontmatter and a title heading."]


def frontmatter_block(frontmatter: Frontmatter, label: str) -> list[str]:
    return [label, "", "```yaml", *frontmatter.text().split("\n")[:-1], "```"]


# === new_ticket ===


# A new ticket is put together in this folder on its shelf and then renamed. The
# dot keeps it out of every list of tickets. One name per shelf is enough, since
# tickets are created under `disk_lock`, and it lets the next call find and
# remove what a crash left behind.
DRAFT_FOLDER = ".duet-new-ticket"
# All an interrupted creation can leave in it: `INDEX.md`, or the file `write_index` replaces it with.
_DRAFT_FILES = (INDEX_FILENAME, INDEX_FILENAME + ".tmp")


@dataclass
class CreatedTicket:
    """A ticket `create_ticket` has made, with what the answer says about it."""

    ticket: Ticket
    owner: TicketOwner
    parent: Ticket | None
    own_projects: list[str] | None
    # The desk the ticket was requested through, or None.
    inherited_by: str | None
    description_note: str

    @property
    def own_workspaces(self) -> list[str] | None:
        return self.own_projects


def new_ticket(env: TicketEnv, name: str, project: str = "", code: str = "",
               ticket_type: str = "task", parent: str = "", shelf: str = "work",
               description: str = "", icon: str = "",
               additional_projects: list[str] | str | None = None) -> str:
    """Create a ticket and describe it. See `create_ticket`."""
    created = create_ticket(env, name, project, code, ticket_type, parent, shelf,
                            description, icon, additional_projects)
    ticket, owner, own = created.ticket, created.owner, created.own_projects
    record(ticket, env.repos)
    summary = [f"{ticket.ticket_type.capitalize()} in {ticket.shelf} of {owner.name}."]
    summary.append(f"Parent: {created.parent.title}." if created.parent else "No parent.")
    if own is not None:
        summary.append(f"Additional projects: {_describe_list(own)}.")
    lines = [f"### Created {ticket.title}", "", *location_lines(ticket, env.repos), "",
             " ".join(summary), ""]
    if created.inherited_by:
        lines += [f"{created.inherited_by} inherits the tickets of {owner.name}, so the ticket "
                  f"was created there, under the code {owner.code}.", ""]
    if note := _name_note(name, ticket.name):
        lines += [f"{note[0].upper()}{note[1:]}.", ""]
    if created.description_note:
        lines += [created.description_note, ""]
    lines += [*frontmatter_block(ticket.frontmatter, f"Frontmatter written to {INDEX_FILENAME}:"),
              "", f"{INDEX_FILENAME} already has a title heading. Add your content below it; "
              f"{_MANAGED_NOTE}."]
    return "\n".join(lines)


def create_ticket(env: TicketEnv, name: str, project: str = "", code: str = "",
                  ticket_type: str = "task", parent: str = "", shelf: str = "work",
                  description: str = "", icon: str = "",
                  additional_projects: list[str] | str | None = None,
                  routine_type: str = "") -> CreatedTicket:
    """Create a ticket: allocate its number and publish its folder with `INDEX.md` in it.

    The ticket goes to the tickets project of `project` (or of the owner
    `code` or `parent` names). Children inherit context unless explicitly
    overridden. A parentless ticket created from a desk lists that desk.
    `routine_type` is the class of a routine, written together with the rest.

    Not idempotent: every successful call creates a new ticket.
    """
    registry = env.workspaces
    ticket_type = (ticket_type or "task").strip().lower()
    shelf = (shelf or "work").strip().lower()
    if ticket_type not in LETTER_BY_TICKET_TYPE:
        raise TicketError(f'`ticket_type` must be "task", "initiative", or "routine"; '
                          f'got "{ticket_type}".')
    if shelf not in ("work", "backlog"):
        raise TicketError(f'new tickets can only be created in "work" or "backlog"; '
                          f'got "{shelf}".')
    slug = _slugify(name)
    description, description_note = _clean_description(description or "")
    icon = _one_line(icon or "")
    routine_type = _clean_routine_type(routine_type)
    if routine_type and ticket_type != "routine":
        raise TicketError(f"a {ticket_type} can't have a `routine-type`: it names a "
                          f"routine's class.")
    with disk_lock():
        if parent:
            parent_number = parse_number(parent)
            owner = resolve_owner(registry, code=parent_number[:3])
            check_same_owner(registry, owner, parent_number, code, project)
            parent_ticket = _validate_parent(owner, parent, ticket_type)
        else:
            if not code and not project:
                raise TicketError("specify `parent`, or a project with `code` or "
                                  f"`project`. {available_codes_hint(registry)}")
            owner = resolve_owner(registry, code, project)
            parent_ticket = None

        inherited_by = None
        if project:
            ref = find_project(registry, project)
            if Path(ref.folder) != owner.folder:
                inherited_by = ref.name
        if additional_projects is None and not parent_ticket and inherited_by:
            manifest, problem = ProjectDirectory(env).inspect(ref)
            if not manifest:
                raise TicketError(problem)
            additional_projects = [f"@{inherited_by}"]
        own = (checked_projects(env, owner, additional_projects)
               if additional_projects is not None else None)

        def compose(number: str) -> Ticket:
            heading = f"# {number} — {humanize_name(slug)}" if slug else f"# {number}"
            frontmatter = Frontmatter(present=True, body=f"\n{heading}\n")
            frontmatter.lines = ["folder-type: ticket", f"ticket-type: {ticket_type}"]
            if routine_type:
                frontmatter.set("routine-type", routine_type)
            if icon:
                frontmatter.set("icon", icon)
            if description:
                frontmatter.set("description", description)
            frontmatter.lines.append(f"opened: {env.today.isoformat()}")
            if own is not None:
                frontmatter.set(ADDITIONAL_PROJECTS, own)
            frontmatter.lines.append(
                f"parent: {parent_ticket.number if parent_ticket else 'null'}")
            folder = owner.folder / shelf / (f"{number}_{slug}" if slug else number)
            return Ticket(number, slug, folder, shelf, frontmatter, owner=owner.folder)

        ticket = compose(_free_number(owner, ticket_type))
        while not _publish(ticket):
            # Someone outside Duet has just made that folder: take the next number.
            owner = load_owner(WorkspaceRef(owner.name, owner.folder), owner.code)
            number = _free_number(owner, ticket_type)
            if number == ticket.number:
                raise TicketError(f"`{ticket.folder}` already exists, but it isn't a ticket "
                                  f"folder. Nothing was changed. Ask the user what it is.")
            ticket = compose(number)
    return CreatedTicket(ticket, owner, parent_ticket, own, inherited_by, description_note)


def _free_number(owner: TicketOwner, ticket_type: str) -> str:
    number = next_number(owner.code, ticket_type, [t.number for t in owner.tickets])
    if number is None:
        raise TicketError(f"no {ticket_type} numbers left for code {owner.code}. Numbers are "
                          f"never reused, so the highest one in use decides.")
    return number


def _publish(ticket: Ticket) -> bool:
    """Put a new ticket on its shelf whole, in one rename. Call under `disk_lock`.

    Before the rename there is no ticket, after it there is one with its
    `INDEX.md`. Returns False if the place is taken: a rename never replaces a
    folder that has anything in it.
    """
    draft = ticket.folder.with_name(DRAFT_FOLDER)
    try:
        # Only the shelf: if the workspace's own folder is gone, it has moved.
        draft.parent.mkdir(exist_ok=True)
        _remove_draft(draft)
        draft.mkdir()
    except OSError as error:
        raise _not_created(ticket, error) from error
    try:
        write_index(draft / INDEX_FILENAME, ticket.frontmatter.render())
        os.rename(draft, ticket.folder)
    except OSError as error:
        with suppress(OSError, TicketError):  # What stays is no ticket; the next call deals with it.
            _remove_draft(draft)
        if os.path.lexists(ticket.folder):
            return False
        raise _not_created(ticket, error) from error
    return True


def _remove_draft(draft: Path) -> None:
    """Remove the draft folder of an interrupted creation, if there is one.

    Only files a creation writes are deleted. With anything else in it, nothing
    is: someone has put it there.

    Raises:
        TicketError: there is something else in the folder.
        OSError: it can't be read or removed.
    """
    if not os.path.lexists(draft):
        return
    if draft.is_symlink() or not draft.is_dir():
        strange = ["it isn't a folder"]
    else:
        with os.scandir(draft) as entries:
            strange = sorted(f"`{entry.name}`" for entry in entries
                             if entry.name not in _DRAFT_FILES
                             or not entry.is_file(follow_symlinks=False))
    if strange:
        raise TicketError(f"Duet puts new tickets together in `{draft}`, but there is something "
                          f"it didn't create: {', '.join(strange)}. Nothing was changed. Ask the "
                          f"user to move it elsewhere, then try again.")
    for name in _DRAFT_FILES:
        (draft / name).unlink(missing_ok=True)
    draft.rmdir()


def _not_created(ticket: Ticket, error: OSError) -> TicketError:
    return TicketError(f"couldn't create `{ticket.folder}`: {error}. Nothing was changed and "
                       f"{ticket.number} is still free. Try again once the drive is available.")


# === move_ticket ===


def _archive_month_dir(owner: TicketOwner, today: date) -> Path:
    """Return this month's archive folder, matching the workspace's existing layout.

    Defaults to `archive/202610`; uses `archive/2026/10` if the archive is
    already organized by year.
    """
    archive = owner.folder / "archive"
    names = [p.name for p in archive.iterdir() if p.is_dir()] if archive.is_dir() else []
    uses_year_folders = (not any(re.fullmatch(r"\d{6}", n) for n in names)
                         and any(re.fullmatch(r"\d{4}", n) for n in names))
    if uses_year_folders:
        return archive / f"{today.year:04d}" / f"{today.month:02d}"
    return archive / f"{today.year:04d}{today.month:02d}"


@dataclass
class MovePlan:
    """What a move does, decided by `plan_move` before anything changes."""

    to: str
    source_shelf: str
    target_dir: Path
    target: Path
    date_field: str | None   # "closed", "reopened", or None for work <-> backlog.
    children: list[Ticket]


def already_there(env: TicketEnv, item: Ticket, to: str) -> str:
    """The answer for a move to the shelf the ticket is already on."""
    record(item, env.repos)
    return "\n".join([f"### {item.title} is already in {to}", "",
                      *location_lines(item, env.repos), "", "No changes."])


def plan_move(owner: TicketOwner, item: Ticket, to: str, today: date) -> MovePlan:
    """The ordinary checks of a move, with nothing changed yet. Call under `disk_lock`."""
    # Only closing and reopening are dated; work <-> backlog is not, and it
    # doesn't touch INDEX.md, so it works even on a file we couldn't read.
    date_field = None
    if to == "archive":
        date_field = "closed"
    elif item.shelf == "archive":
        date_field = "reopened"
    if date_field:
        require_editable(item)
    elif to == "backlog" and item.read_error:
        # A ticket shelved with its branch would lose it from the records.
        raise TicketError(
            f"can't read `{item.index_path}` ({item.read_error}), so Duet can't confirm "
            f"that {item.title} has no branch, and shelving a ticket with a branch would "
            f"lose it. Nothing was changed. Ask the user to fix the file.")
    children = owner.children(item.number)
    if to == "archive":
        open_children = [t for t in children if t.shelf != "archive"]
        if open_children:
            names = ", ".join(t.title for t in open_children)
            raise TicketError(
                f"{item.title} still has open tickets: {names}. Close them or "
                f"reassign them with `{hints.edit()}` first.")
        unknown = [t for t in owner.unreadable if t.shelf != "archive"]
        if item.is_group and unknown:
            names = ", ".join(t.title for t in unknown)
            raise TicketError(
                f"can't confirm that {item.title} has no open tickets, because "
                f"{INDEX_FILENAME} could not be read for {names}. Nothing was changed. "
                f"Ask the user to fix the file.")
        target_dir = _archive_month_dir(owner, today)
    else:
        target_dir = owner.folder / to
    target = target_dir / item.folder.name
    if target.exists():
        raise TicketError(f"`{target}` already exists, so {item.title} can't be moved "
                          f"there. Nothing was changed. Ask the user how to resolve "
                          f"the conflict.")
    return MovePlan(to, item.shelf, target_dir, target, date_field, children)


def apply_move(owner: TicketOwner, item: Ticket, plan: MovePlan, today: date,
               write: bool = False) -> Ticket | None:
    """Move the folder, writing `INDEX.md` with it when the move is dated or `write` is set.

    The caller has already changed the frontmatter it wants written. Returns
    the closed parent of a reopened ticket, for the answer. Call under `disk_lock`.
    """
    try:
        plan.target_dir.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise TicketError(f"couldn't create `{plan.target_dir}`: {error}. Nothing was "
                          f"changed. Try again once the drive is available.") from error
    if plan.date_field:
        ensure_frontmatter(item)
        dates = item.frontmatter.get_list(plan.date_field) + [today.isoformat()]
        item.frontmatter.set(plan.date_field, dates)
    if plan.date_field or write:
        move_folder_and_write(item, plan.target)
    else:
        with folder_lock(item.number, MOVE_FOLDER_WAIT_SECONDS):
            _move_folder(item, plan.target)
    closed_parent = _closed_parent(owner, item) if plan.source_shelf == "archive" else None
    item.shelf = plan.to
    return closed_parent


def move_lines(env: TicketEnv, item: Ticket, plan: MovePlan,
               closed_parent: Ticket | None, extra: list[str] | None = None) -> list[str]:
    """The answer for a move: where the ticket is now, then what else happened."""
    number = item.number
    lines = [f"### Moved {item.title} from {plan.source_shelf} to {plan.to}", "",
             *location_lines(item, env.repos)]
    if plan.date_field:
        lines += _created_index_note(item)
    if extra:
        lines += ["", *extra]
    if plan.children:
        stay = "stays where it is" if len(plan.children) == 1 else "stay where they are"
        lines += ["", f"Only {number} was moved; the "
                      f"{pluralize(len(plan.children), 'ticket')} under it {stay}."]
    if closed_parent:
        lines += ["", f"Note: its parent {closed_parent.title} is closed. Reopen the parent "
                      f'with `{hints.reopen(closed_parent.number)}` or '
                      f"give this ticket another parent with `{hints.edit()}`."]
    if plan.date_field:
        dates = item.frontmatter.get_list(plan.date_field)
        kept = " Earlier dates were kept." if len(dates) > 1 else ""
        lines += ["", f"Added `{plan.date_field}: {env.today.isoformat()}` to the "
                      f"frontmatter.{kept}",
                  "", *frontmatter_block(item.frontmatter, "Updated frontmatter:")]
    return lines


def move_plain(env: TicketEnv, owner: TicketOwner, item: Ticket, to: str) -> str:
    """Move a ticket that has no branch. Call under `disk_lock`, for the whole move."""
    if item.shelf == to:
        return already_there(env, item, to)
    plan = plan_move(owner, item, to, env.today)
    closed_parent = apply_move(owner, item, plan, env.today)
    record(item, env.repos)
    return "\n".join(move_lines(env, item, plan, closed_parent))


def _closed_parent(owner: TicketOwner, ticket: Ticket) -> Ticket | None:
    """Return the ticket's parent if that parent is in the archive."""
    parents = owner.find(ticket.parent) if ticket.parent else []
    return parents[0] if parents and parents[0].shelf == "archive" else None


# === edit_ticket ===


def edit_ticket(env: TicketEnv, ticket: str,
                name: str | None = None, parent: str | None = None,
                icon: str | None = None, description: str | None = None,
                routine_type: str | None = None,
                additional_projects: list[str] | str | None = None) -> str:
    """Change a ticket's name, parent, icon, description, routine type, or additional projects.

    For every field, None means "leave unchanged" and an empty string means
    "clear" (a name can't be cleared). Idempotent: if the ticket already has
    the requested values, the call succeeds without writing anything.
    """
    if all(value is None for value in (name, parent, icon, description, routine_type,
                                       additional_projects)):
        raise TicketError("nothing to change. Pass at least one of `name`, `parent`, "
                          "`icon`, `description`, `routine_type`, or `additional_projects`. "
                          "To clear a field, pass an empty string; null leaves it unchanged.")
    if name is not None and not name.strip():
        raise TicketError("a ticket's name can't be cleared. Pass the new name, or leave "
                          "`name` out to keep the current one.")
    slug = _slugify(name) if name is not None else None
    icon = _one_line(icon) if icon is not None else None
    description_note = ""
    if description is not None:
        description, description_note = _clean_description(description)
    routine_type = _clean_routine_type(routine_type) if routine_type is not None else None
    return _edit_one(env, ticket, name, slug, parent, icon, description,
                     description_note, routine_type, additional_projects)


# The person's own notebook of a ticket. Files written for the person start with a capital letter.
NOTEPAD_FILENAME = "Notepad.md"


def notepad_heading(number: str, name: str) -> str:
    """The first line of a new notepad: `# DUE017 · Intent Switcher · Notepad`.

    The same line the VS Code extension writes (`notepadHeading`), so a notepad
    reads the same whichever shell made it.
    """
    words = humanize_name(name)
    return f"# {number} · {words} · Notepad" if words else f"# {number} · Notepad"


def prepare_ticket(env: TicketEnv, ticket: str) -> str:
    """Make the folder of an existing ticket ready to work in.

    Ready means the folder has the person's notepad, `Notepad.md`. A missing one
    is created with its heading and an empty line. An existing one is never
    touched, not even its heading: the file is the person's. Idempotent.
    """
    number = parse_number(ticket)
    with disk_lock():
        owner = resolve_owner(env.workspaces, code=number[:3])
        item = find_ticket(owner, number)
        path = item.folder / NOTEPAD_FILENAME
        try:
            # Exclusive: never over a file that is there, whatever the case of its name on this disk.
            file = open(path, "x", encoding="utf-8", newline="")
        except OSError as error:
            # Windows refuses to open a folder with "access denied" rather than "file exists".
            if not isinstance(error, FileExistsError) and not path.is_dir():
                raise TicketError(f"couldn't create `{path}`: {error}. Nothing was changed.") from error
            if not path.is_file():
                raise TicketError(f"`{path}` is not a file, so {item.title} has no notepad. Nothing was "
                                  f"changed. Ask the user what it is before moving it.") from None
            outcome = "No changes."
        else:
            try:
                with file:
                    file.write(f"{notepad_heading(number, item.name)}\n\n")
            except OSError as error:
                raise TicketError(f"created `{path}`, but couldn't write its heading: {error}. The file is "
                                  f"there and may be empty; it will not be written again.") from error
            outcome = f"Created `@{number}/{NOTEPAD_FILENAME}`."
        record(item, env.repos)
        return "\n".join([f"### {item.title} is ready", "",
                          *location_lines(item, env.repos), "", outcome])


def _describe_change(label: str, old: str | None, new: str | None, quote: bool = False,
                     suffix: str = "") -> str:
    """One change line that names the previous value, so the change can be reported or undone."""
    show = (lambda value: f'"{value}"') if quote else (lambda value: value)
    if not new:
        return f"{label} cleared (was {show(old)})"
    if not old:
        return f"{label} set to {show(new)}{suffix}"
    return f"{label} changed from {show(old)} to {show(new)}{suffix}"


def _describe_list(value: list[str] | None) -> str | None:
    return None if value is None else ", ".join(value) or "[]"


def _edit_additional_projects(item: Ticket, value: list[str] | None, changes: list[str]) -> None:
    fm = item.frontmatter
    try:
        if fm.mixed_endings:
            raise FieldError("Mixed frontmatter line endings.")
        old = fm.additional_projects()
        if value != old:
            ensure_frontmatter(item)
            fm.set(ADDITIONAL_PROJECTS, value)
            changes.append(_describe_change("Additional projects", _describe_list(old), _describe_list(value)))
    except FieldError as error:
        raise TicketError(f"`{item.index_path}`: {error} Nothing was changed.") from error


def _edit_one(env: TicketEnv, ticket: str, name: str | None,
              slug: str | None, parent: str | None, icon: str | None,
              description: str | None, description_note: str = "",
              routine_type: str | None = None,
              additional_projects: list[str] | str | None = None) -> str:
    registry, today = env.workspaces, env.today
    number = parse_number(ticket)
    with disk_lock():
        owner = resolve_owner(registry, code=number[:3])
        item = find_ticket(owner, number)
        require_editable(item)
        if routine_type and item.ticket_type != "routine":
            raise TicketError(f"{item.title} is a {item.ticket_type}. Only a routine has a "
                              f"`routine-type`: it names the routine's class.")
        changes: list[str] = []
        if parent is not None:
            try:
                item.parent_number()
            except FieldError as error:
                raise TicketError(f"`{item.index_path}`: {error} Nothing was changed.") from error
        if additional_projects is not None:
            _edit_additional_projects(
                item, checked_projects(env, owner, additional_projects), changes)
        target = item.folder
        old_name, old_folder_name = item.name, item.folder.name

        if slug == item.name:
            slug = None
        if slug is not None:
            target = item.folder.with_name(f"{number}_{slug}")
            # On a case-insensitive filesystem, a case-only rename finds the folder itself.
            if target.exists() and not target.samefile(item.folder):
                raise TicketError(f"`{target}` already exists. Pick a different name.")

        old_parent = owner.find(item.parent)[0] if item.parent and owner.find(item.parent) else None
        old_parent_title = old_parent.title if old_parent else item.parent
        new_parent: Ticket | None = None
        clear_parent = parent is not None and not parent.strip()
        if parent is not None and not clear_parent:
            if not TICKET_NUMBER_RE.fullmatch(parent.strip().lstrip("@").upper()):
                # Callers reach for "none" or "null" here; point them at the real way.
                raise TicketError(
                    f"`{parent}` is not a valid ticket number. Expected the 3-letter "
                    f"ticket code followed by 3 characters, e.g. DUE009, DUEX01, or "
                    f"DUEA01. To clear the parent, pass an empty string.")
            new_parent = _validate_parent(owner, parent, item.ticket_type, child=number)

        ensure_frontmatter(item)
        fm = item.frontmatter
        if slug is not None:
            fm.set("renamed-from", fm.get_list("renamed-from") + [old_folder_name])
            fm.set("renamed", fm.get_list("renamed") + [today.isoformat()])
            note = _name_note(name, slug)
            changes.append(f"Renamed {old_folder_name} to {target.name}"
                           + (f" ({note})" if note else ""))
            changes.append(_rename_title_heading(fm, number, old_name, slug))
        if new_parent is not None and item.parent != new_parent.number:
            fm.set("parent", new_parent.number)
            changes.append(_describe_change("Parent", old_parent_title, new_parent.title))
        elif clear_parent and item.parent is not None:
            fm.set("parent", "null", raw=True)
            changes.append(f"Parent cleared (was {old_parent_title})")

        for key, label, value, quote in (("icon", "Icon", icon, False),
                                         ("description", "Description", description, True),
                                         ("routine-type", "Routine type", routine_type, False)):
            old = fm.get(key)
            if value is None or (old or "") == value:
                continue
            fm.set(key, value or None)
            changes.append(_describe_change(label, old, value, quote=quote))

        if not changes:
            record(item, env.repos)
            return "\n".join([f"### {item.title} is already up to date", "",
                              *location_lines(item, env.repos), "", "No changes."])

        if slug is not None:
            move_folder_and_write(item, target)
        else:
            write_frontmatter(item)

    if slug is not None:
        item.name = slug
    record(item, env.repos)
    title = item.title
    # The word-rule note matters only when this call wrote the description;
    # an idempotent retry that changed nothing shouldn't repeat it.
    description_changed = any(change.startswith("Description ") for change in changes)
    note_lines = [description_note, ""] if description_note and description_changed else []
    lines = [f"### Updated {title}", "", *location_lines(item, env.repos),
             *_created_index_note(item), "",
             *[f"* {change}" for change in changes], "", *note_lines,
             *frontmatter_block(fm, "Updated frontmatter:")]
    return "\n".join(lines)


def _rename_title_heading(frontmatter: Frontmatter, number: str, old_name: str,
                          slug: str) -> str:
    """Give the title heading in the body the ticket's new name. Returns the change line.

    A ticket's name appears in three places: the folder, the frontmatter
    history, and the first `# ` heading of `INDEX.md`. A rename that left the
    heading behind would leave the ticket with two names. The heading is
    rewritten only where it contains the old name, as words or as it stands
    in the folder name; anything else in it is kept. A heading that doesn't
    mention the old name was written for another reason and is left alone.
    """
    lines = frontmatter.body.split("\n")
    for index, line in enumerate(lines):
        heading = line.rstrip("\r")
        if not heading.startswith("# "):
            continue
        new_title = humanize_name(slug)
        if not old_name and heading.strip() == f"# {number}":
            # A ticket that had only a number gets its first name.
            renamed = f"# {number} — {new_title}"
            lines[index] = renamed + line[len(heading):]
            frontmatter.body = "\n".join(lines)
            return f"Title heading changed from `{heading}` to `{renamed}`"
        for old_form in (humanize_name(old_name), old_name, old_name.replace("_", " ")):
            if old_form and old_form in heading:
                renamed = heading.replace(old_form, new_title, 1)
                if renamed == heading:
                    return f"Title heading already reads `{heading}`"
                lines[index] = renamed + line[len(heading):]
                frontmatter.body = "\n".join(lines)
                return f"Title heading changed from `{heading}` to `{renamed}`"
        return f"Title heading left as is: `{heading}` doesn't mention the old name"
    return f"{INDEX_FILENAME} has no title heading to rename"
