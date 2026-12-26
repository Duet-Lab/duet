"""Resolution of alpha paths for agents — the `resolve_paths` MCP tool.

An alpha path is `@<head>/<rest>`. `<head>` is, in this order:

1. ``DuetData``, the machine's Duet data folder (``@DuetData/intents``), the
   same address orientation and the Intent Tab section give agents;
2. a repo dir under ``<DuetData>/repos`` (``@Duet.git``);
3. a workspace name, canonical as in the entities DB (``@DuetLab``);
4. a ticket number (``@DUE009``, ``@DUEX01``) — three letters of the
   ticket code of its owner workspace, then three characters of the number.
   A leading letter in the number types the ticket: ``X`` program, ``A``
   routine, none a project.

A ticket resolves through the workspace whose `INDEX.md` frontmatter declares
that code as its own `ticket-code` (``inherit`` is not a code); its folder
``<number>_*`` is searched at any depth (bounded) inside the workspace's
``work/``, ``backlog/`` and ``archive/``, and the state is the first of those
folders. Codes are read live from `INDEX.md` on each call, so a code the agent
has just added works on the next call, without waiting for a rescan.

The form of an address, the repo and workspace heads and the containment check
are not decided here: they are `services/at_paths.py`, the same code that
resolves deploy declarations. This module adds what an agent needs on top —
the ``DuetData`` and ticket heads, and an explanation for every failure, because its reader has to
act on the answer. `render_markdown` turns the results into the tool's text;
the structured results are the contract for any future JSON API.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from normalization import normalize_path
from services.at_paths import (
    AtPathError,
    canonical_at_path,
    find_base,
    join_under,
    parse_at_path,
)
from services.manifest import INDEX_FILENAME, read_manifest


# The head that names the Duet data folder. It is checked before repos and
# workspaces, so a workspace registered under this name can't take it over.
DATA_HEAD = "DuetData"

# `DUE009`, `DUEX01`, `DUEA01`: code + (three digits | letter + two digits).
TICKET_NUMBER_RE = re.compile(r"([A-Z]{3})(\d{3}|[A-Z]\d{2})")
# Any ticket folder: `<number>` or `<number>_<name>`.
TICKET_FOLDER_RE = re.compile(r"[A-Z]{3}(?:\d{3}|[A-Z]\d{2})(?:_|$)")

# Where a workspace keeps its tickets; the first one on the path is the state.
STATUS_DIRS = ("work", "backlog", "archive")
STATE_BY_DIR = {"work": "active", "backlog": "waiting", "archive": "closed"}
# Grouping levels allowed below a status dir: `archive/2026/09/<ticket>`.
MAX_GROUPING_DEPTH = 3

# Ticket type by the leading letter of the number.
TICKET_TYPE_BY_LETTER = {"": "Project", "X": "Program", "A": "Routine"}
UNKNOWN_TICKET_TYPE = "Ticket"
# The same words the `tickets` tool uses for a ticket's state; a closed ticket
# also gets its archive month here when the folder shows one.
STATE_LABELS = {"active": "in work", "waiting": "in backlog", "closed": "closed (archived)"}
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August",
          "September", "October", "November", "December")

# What the agent is told when an address is refused by its form alone.
# Messages follow the ticket tools: lowercase, what is wrong, then what to do.
# `render_markdown` puts `Error:` in front.
_FORM_REFUSALS = {
    "not_alpha_path": "not an alpha path. An alpha path starts with `@` and a workspace "
                      "name, a repo, a ticket number, or `DuetData`, e.g. "
                      "`@DuetLab/INDEX.md`, `@Duet.git/README.md`, `@DUE009`, or "
                      "`@DuetData/repos`.",
    "dot_segment": "an alpha path can't contain `.` or `..` segments. Write the full "
                   "path from the workspace, repo, ticket, or `@DuetData`.",
}


@dataclass
class WorkspaceRef:
    """A registered workspace: canonical name, absolute Drive folder, parent's name."""

    name: str
    folder: Path
    # The name of the parent workspace in the registry; None for a root workspace.
    parent: str | None = None


@dataclass
class TicketInfo:
    number: str
    letter: str        # "" project, "X" program, "A" routine, other letter
    state: str         # "active" | "waiting" | "closed"
    owner: str         # name of the owner workspace
    archive_month: tuple[int, int] | None = None  # (year, month)


@dataclass
class Resolution:
    """The answer for one requested alpha path.

    `absolute` is set whenever a path can be built, even for a file that does
    not exist yet (`exists` is then False and `nearest` names the closest
    existing folder), because the agent may be about to create it.
    `error` is set when the path does not resolve; `error_code` is stable.
    """

    path: str
    absolute: Path | None = None
    exists: bool = False
    nearest: tuple[str, Path] | None = None
    ticket: TicketInfo | None = None
    # The ticket's branch block (`services/tickets/branch_info.py`); empty without branches.
    branch_lines: list[str] = field(default_factory=list)
    error_code: str | None = None
    error: str | None = None


def resolve_paths(
    paths: list[str],
    repos_path: Path | None,
    workspaces: list[WorkspaceRef],
    data_path: Path | None = None,
) -> list[Resolution]:
    """Resolve each alpha path; one `Resolution` per input, in input order.

    Args:
        paths: Alpha paths as the agent wrote them.
        repos_path: ``<DuetData>/repos``, or None if it doesn't exist.
        workspaces: The registered workspaces.
        data_path: The DuetData folder, the base of ``@DuetData``; without it
            that head is unknown.
    """
    resolver = _Resolver(repos_path, workspaces, data_path)
    return [resolver.resolve(p) for p in paths]


class _Resolver:
    def __init__(self, repos_path: Path | None, workspaces: list[WorkspaceRef],
                 data_path: Path | None):
        self.repos_path = repos_path
        self.data_path = data_path
        self.workspaces = workspaces
        self.workspace_folders = {w.name: w.folder for w in workspaces}
        self._codes: dict[str, str | None] | None = None  # name → `ticket-code` as written

    # --- entry point ---

    def resolve(self, raw: str) -> Resolution:
        res = Resolution(path=canonical_at_path(raw))
        try:
            parsed = parse_at_path(res.path)
        except AtPathError as e:
            return _fail(res, e.code, _FORM_REFUSALS[e.code])
        head, rest = parsed.head, parsed.rest

        if head == DATA_HEAD and self.data_path is not None:
            return self._finish(res, head, self.data_path, rest)

        base = find_base(head, self.repos_path, self.workspace_folders)
        if base is not None:
            return self._finish(res, head, base, rest)

        match = TICKET_NUMBER_RE.fullmatch(head)
        if match:
            return self._resolve_ticket(res, head, match.group(1), rest)

        return _fail(res, "unknown_head", self._unknown_head_message(head))

    # --- tickets ---

    def _resolve_ticket(self, res: Resolution, number: str, code: str, rest: str) -> Resolution:
        owners = [w for w in self.workspaces if self._code_of(w) == code]

        if len(owners) > 1:
            names = ", ".join(w.name for w in owners)
            return _fail(res, "ticket_code_conflict",
                         f"ticket code {code} is declared by multiple workspaces: "
                         f"{names}. Remove it from all but one.")

        if not owners:
            return self._unregistered_code(res, number, code)

        owner = owners[0]
        found = find_ticket_folders(Path(owner.folder), number)
        if not found:
            return _fail(res, "ticket_not_found",
                         f"ticket {number} not found in {owner.name} "
                         f"(checked work, backlog, and archive).")
        if len(found) > 1:
            listing = ", ".join(f"`{f}`" for f, _ in found)
            return _fail(res, "ticket_ambiguous",
                         f"multiple folders in {owner.name} use ticket number {number}: "
                         f"{listing}. This needs a human decision: ask the user which one "
                         f"to keep. Don't delete or renumber folders yourself.")

        folder, parts = found[0]
        res.ticket = _ticket_info(number, owner.name, parts)
        res.branch_lines = self._branch_lines(number, folder)
        return self._finish(res, number, folder, rest)

    def _branch_lines(self, number: str, folder: Path) -> list[str]:
        """The ticket's branches and worktrees, as every answer about a ticket shows them."""
        # Imported here: `services.tickets` imports this module.
        from services.tickets.branch_info import BranchFields, block_lines
        from services.tickets.frontmatter import Frontmatter
        try:
            text = (folder / "INDEX.md").read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError):
            return []
        return block_lines(number, BranchFields.of(Frontmatter.parse(text)), self.repos_path)

    def _unregistered_code(self, res: Resolution, number: str, code: str) -> Resolution:
        hits = [(w, found) for w in self.workspaces
                if (found := find_ticket_folders(Path(w.folder), number))]
        head = f"no workspace has ticket code {code}."

        if not hits:
            return _fail(res, "ticket_code_unregistered",
                         f"{head} No workspace has a ticket folder {number}_* either "
                         f"(checked work, backlog, and archive).")

        if len(hits) > 1:
            lines = ", ".join(f"{w.name} (`{found[0][0]}`)" for w, found in hits)
            return _fail(res, "ticket_code_unregistered",
                         f"{head} A folder {number}_* exists in several workspaces: "
                         f"{lines}. Only one workspace can own a code: ask the user "
                         f"which one.")

        workspace, found = hits[0]
        folder = found[0][0]
        other = self._code_of(workspace)
        if other:
            return _fail(res, "ticket_code_unregistered",
                         f"{head} `{folder}` is in {workspace.name}, whose ticket code "
                         f"is {other}.")
        index = Path(workspace.folder) / INDEX_FILENAME
        return _fail(res, "ticket_code_unregistered",
                     f"{head} `{folder}` is in {workspace.name}. Add "
                     f"`ticket-code: {code}` to the frontmatter of `{index}` and try again.")

    def _code_of(self, workspace: WorkspaceRef) -> str | None:
        """The workspace's own ticket code; None for `inherit` or no code."""
        if self._codes is None:
            self._codes = {}
            for w in self.workspaces:
                manifest = read_manifest(w.folder)
                self._codes[w.name] = manifest.own_ticket_code if manifest else None
        return self._codes.get(workspace.name)

    # --- shared tail ---

    def _finish(self, res: Resolution, head: str, base: Path, rest: str) -> Resolution:
        if not base.is_dir():
            # A registered folder that moved or sits on an unmounted drive: refuse this
            # address alone, so the rest of the call still resolves.
            return _fail(res, "root_unavailable",
                         f"the folder of `@{head}` is not available: `{base}`. It may have "
                         f"moved or its drive may not be mounted; if it moved, run `scan`.")
        try:
            target = join_under(base, rest)
        except AtPathError as e:
            return _fail(res, e.code, f"the path escapes `@{head}`.")
        res.absolute = target
        res.exists = target.exists()
        if not res.exists:
            nearest = target.parent
            while nearest != base and not nearest.exists():
                nearest = nearest.parent
            relative = nearest.relative_to(base).as_posix()
            alpha = f"@{head}" if relative == "." else f"@{head}/{relative}"
            res.nearest = (normalize_path(alpha), nearest)
        return res

    def _unknown_head_message(self, head: str) -> str:
        candidates = [w.name for w in self.workspaces]
        if self.data_path is not None:
            candidates.append(DATA_HEAD)
        if self.repos_path is not None and self.repos_path.is_dir():
            with os.scandir(self.repos_path) as entries:
                candidates += [e.name for e in entries if e.is_dir()]
        lowered = head.casefold()
        close = sorted({normalize_path(n) for n in candidates if normalize_path(n).casefold() == lowered})
        message = (f"`@{head}` is not `@{DATA_HEAD}`, a workspace, a repo, or a ticket "
                   f"number. A workspace "
                   f"name must match the name Duet registers exactly; a ticket number is "
                   f"the 3-letter ticket code followed by 3 characters, e.g. DUE009 "
                   f"or DUEX01.")
        if close:
            message += " Did you mean " + ", ".join(f"`@{n}`" for n in close) + "?"
        return message


def find_ticket_folders(workspace_folder: Path, number: str) -> list[tuple[Path, list[str]]]:
    """Find folders named `<number>` or `<number>_*` in a workspace's status dirs.

    Returns `(folder, parts)` pairs, where `parts` is the path from the
    workspace folder (`["archive", "2026", "09"]`) without the ticket itself.
    Never descends into another ticket's folder: a ticket's materials are not
    a place where other tickets of the workspace live.
    """
    return [
        (folder, parts)
        for folder, parts, name in list_ticket_folders(workspace_folder)
        if name == number or name.startswith(number + "_")
    ]


def list_ticket_folders(
    workspace_folder: Path, strict: bool = False
) -> list[tuple[Path, list[str], str]]:
    """List every ticket folder in a workspace's status dirs.

    Returns `(folder, parts, name)` tuples, where `parts` is the same as in
    `find_ticket_folders` and `name` is the NFC-normalized folder name. The
    resolver and the ticket tools share this walk, so a number the tools
    consider free is guaranteed to be one the resolver can't find.

    With `strict=True`, an unreadable folder raises `OSError` instead of
    being treated as empty; allocating a number without seeing it could
    produce a duplicate. A missing status dir is treated as empty either way.
    """
    found: list[tuple[Path, list[str], str]] = []
    for status in STATUS_DIRS:
        _walk(workspace_folder / status, [status], 0, found, strict)
    return found


def _walk(folder: Path, parts: list[str], depth: int,
          found: list[tuple[Path, list[str], str]], strict: bool) -> None:
    try:
        with os.scandir(folder) as it:
            entries = sorted(it, key=lambda e: e.name)
    except (FileNotFoundError, NotADirectoryError):
        return
    except OSError:
        if strict:
            raise
        return
    for entry in entries:
        if entry.name.startswith(".") or not entry.is_dir():
            continue
        name = normalize_path(entry.name)
        if TICKET_FOLDER_RE.match(name):
            found.append((Path(entry.path), list(parts), name))
        elif depth < MAX_GROUPING_DEPTH:
            _walk(Path(entry.path), parts + [name], depth + 1, found, strict)


def _ticket_info(number: str, owner: str, parts: list[str]) -> TicketInfo:
    letter = number[3] if number[3].isalpha() else ""
    status = parts[0]
    month = _archive_month(parts[1:]) if status == "archive" else None
    return TicketInfo(number=number, letter=letter, state=STATE_BY_DIR[status],
                      owner=owner, archive_month=month)


def _archive_month(grouping: list[str]) -> tuple[int, int] | None:
    """`["202609"]` or `["2026", "09"]` → (2026, 9); anything else → None."""
    if len(grouping) == 1 and re.fullmatch(r"\d{6}", grouping[0]):
        year, month = int(grouping[0][:4]), int(grouping[0][4:])
    elif (len(grouping) == 2 and re.fullmatch(r"\d{4}", grouping[0])
          and re.fullmatch(r"\d{2}", grouping[1])):
        year, month = int(grouping[0]), int(grouping[1])
    else:
        return None
    return (year, month) if 1 <= month <= 12 else None


def _fail(res: Resolution, code: str, message: str) -> Resolution:
    res.error_code = code
    res.error = message
    return res


# === Markdown rendering for the MCP tool ===


def describe_ticket(ticket: TicketInfo) -> str:
    """`Project DUE002, closed (archived September 2026). Owner workspace: DuetLab.`"""
    word = TICKET_TYPE_BY_LETTER.get(ticket.letter, UNKNOWN_TICKET_TYPE)
    state = STATE_LABELS[ticket.state]
    if ticket.state == "closed" and ticket.archive_month:
        year, month = ticket.archive_month
        state = f"closed (archived {MONTHS[month - 1]} {year})"
    return f"{word} {ticket.number}, {state}. Owner workspace: {ticket.owner}."


def render_markdown(results: list[Resolution]) -> str:
    """One `### <alpha path>` section per result, in request order."""
    sections = []
    for res in results:
        lines = [f"### {res.path}", ""]
        if res.error:
            lines.append(f"Error: {res.error}")
        else:
            lines.append(f"`{res.absolute}`")
            if res.ticket:
                lines += ["", describe_ticket(res.ticket)]
                if res.branch_lines:
                    lines += ["", *res.branch_lines]
            if not res.exists and res.nearest:
                alpha, folder = res.nearest
                lines += ["", f"Doesn't exist yet. Nearest existing folder: `{alpha}`",
                          f"`{folder}`"]
        sections.append("\n".join(lines))
    return "\n\n".join(sections)
