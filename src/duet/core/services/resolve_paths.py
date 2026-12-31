"""Resolution of alpha paths for agents — the `resolve_paths` MCP tool.

An alpha path is `@<head>/<rest>`. `<head>` is, in this order:

1. ``DuetData``, the machine's Duet data folder (``@DuetData/intents``), the
   same address orientation and the Intent Tab section give agents;
2. ``UserData``, the person's home folder (``@UserData/Downloads``), for files
   that belong to no project: downloads, documents;
3. a repo dir under ``<DuetData>/repos`` (``@Duet.git``);
4. a workspace name, canonical as in the entities DB (``@DuetLab``);
5. a ticket number (``@DUE009``, ``@DUEX01``) — three letters of the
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
the ``DuetData``, ``UserData`` and ticket heads, and an explanation for every failure, because its reader has to
act on the answer. `render_markdown` turns the results into the tool's text;
the structured results are the contract for any future JSON API.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePath

from duet.core import hints
from duet.core.normalization import normalize_path
from duet.core.services.at_paths import (
    AtPathError,
    canonical_at_path,
    find_base,
    join_under,
    parse_at_path,
)
from duet.core.services.manifest import INDEX_FILENAME, read_manifest


# The head that names the Duet data folder. It is checked before repos and
# workspaces, so a workspace registered under this name can't take it over.
DATA_HEAD = "DuetData"
# The head that names the person's home folder, checked right after `DATA_HEAD`
# for the same reason.
USER_HEAD = "UserData"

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
TICKET_TYPE_BY_LETTER = {"": "Task", "X": "Initiative", "A": "Routine"}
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
    "not_alpha_path": "not an alpha path. An alpha path starts with `@` and a project "
                      "name, a repo, a ticket number, `DuetData`, or `UserData`, e.g. "
                      "`@DuetLab/INDEX.md`, `@Duet.git/README.md`, `@DUE009`, "
                      "`@DuetData/repos`, or `@UserData/Downloads`.",
    "dot_segment": "an alpha path can't contain `.` or `..` segments. Write the full "
                   "path from the project, repo, ticket, `@DuetData`, or `@UserData`.",
}


def user_data_path() -> Path | None:
    """The person's home folder, the base of ``@UserData``; None if the system names none."""
    try:
        return Path.home()
    except RuntimeError:
        return None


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
    # The folder the head stands for; `absolute` never leaves it.
    base: Path | None = None
    # The head the path resolved through, without `@`: a project name, `DuetData`, a number.
    head: str | None = None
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


def locate_paths(
    paths: list[str],
    repos_path: Path | None,
    workspaces: list[WorkspaceRef],
    data_path: Path | None,
    codes: Mapping[str, str],
) -> list[dict]:
    """Resolve alpha paths for a shell that shows files: where each is, and its one address.

    Args:
        paths: Alpha paths as the person reached them, e.g. through a parent workspace.
        codes: Workspace name → its own ticket code, as the last scan read them.
            A shell asks on every folder it opens; reading every `INDEX.md` each
            time would depend on every cloud drive. A code the scan doesn't have
            yet is read from disk.

    Returns one record per input, in input order: `address` as asked, then
    either `path`, `root` (the folder it must stay inside), `exists`, and
    `canonical`, or `error` with its stable `code`. `canonical` is the address
    to copy, keep, and compare: the same file reached two ways has one.
    """
    resolvers = [_Resolver(repos_path, workspaces, data_path, codes, for_shell=True)]

    def resolve(raw: str) -> Resolution:
        res = resolvers[-1].resolve(raw)
        if res.error_code == "ticket_code_unregistered" and resolvers[-1].scanned:
            # From here on the codes come from disk, for the same reason as in `_Addresses`.
            resolvers.append(_Resolver(repos_path, workspaces, data_path, for_shell=True))
            res = resolvers[-1].resolve(raw)
        return res

    addresses = _Addresses(repos_path, workspaces, data_path, codes)
    records = []
    for raw in paths:
        res = resolve(raw)
        if res.error:
            records.append({"address": res.path, "error": res.error, "code": res.error_code})
            continue
        place = addresses.place(res)
        canonical = addresses.of(place)
        if res.head == USER_HEAD and canonical and canonical.split("/")[0] == "@" + USER_HEAD:
            # No deeper head claims the place: keep the way the person came, not the link's target.
            canonical = res.path
        # The one address must lead to the same place, or it is no address of this file:
        # a ticket number that two folders carry, a folder the shelves' walk skips.
        if canonical and canonical != res.path:
            back = resolve(canonical)
            if back.error or addresses.place(back) != place:
                canonical = None
        records.append({"address": res.path, "path": str(res.absolute), "root": str(res.base),
                        "exists": res.exists, "canonical": canonical or res.path})
    return records


class _Addresses:
    """The one alpha path of a folder or file, the rule the extension's Copy @-Path follows.

    Inside a ticket folder it is `@<number>/…`, which survives a move between
    shelves. Otherwise it starts at the deepest registered workspace that holds
    the path, then at a repo dir, then at `@DuetData`, and last at `@UserData`,
    which holds most of the rest; the extension doesn't know `@UserData` yet,
    so that last step is the shell's alone. Only a folder is a head:
    a file `work/DUE009_notes.md` is a file of its workspace, and a file right
    in `repos` is a file of `@DuetData`. Folders are compared
    with symlinks resolved: a root may be configured through one
    (`~/Google Drive`) and reached through another.
    """

    def __init__(self, repos_path: Path | None, workspaces: list[WorkspaceRef],
                 data_path: Path | None, codes: Mapping[str, str]):
        self._repos = repos_path.resolve() if repos_path else None
        self._data = data_path.resolve() if data_path else None
        home = user_data_path()
        self._home = home.resolve() if home else None
        roots = [(Path(w.folder).resolve(), w.name) for w in workspaces]
        self._roots = sorted(roots, key=lambda root: len(root[0].parts), reverse=True)
        self._folders = {w.name: Path(w.folder) for w in workspaces}
        self._codes = dict(codes)
        self._read: set[str] = set()
        self._resolved: dict[Path, Path] = {}

    def place(self, res: Resolution) -> Path:
        """Where a resolution leads. Symlinks below its base are not followed: the name is the address.

        Except below `@UserData`: the head of what has no other, it holds the links to cloud
        drives (`~/Dropbox` → `~/Library/CloudStorage/Dropbox`), and a project reached through
        one is still that project.
        """
        if res.head == USER_HEAD:
            try:
                return res.absolute.resolve()
            except (OSError, RuntimeError):  # a link loop
                pass
        if res.base not in self._resolved:
            self._resolved[res.base] = res.base.resolve()
        return self._resolved[res.base].joinpath(*res.absolute.relative_to(res.base).parts)

    def _code(self, workspace: str, folder: str) -> str | None:
        """The workspace's own ticket code. The scan may not have it yet, or have the one before:
        when a folder looks like a ticket of another code, the workspace's `INDEX.md` is read, once."""
        code = self._codes.get(workspace)
        if (not code or not folder.startswith(code)) and workspace not in self._read:
            self._read.add(workspace)
            manifest = read_manifest(self._folders[workspace])
            code = self._codes[workspace] = manifest.own_ticket_code if manifest else None
        return code

    def of(self, path: Path) -> str | None:
        """The address of a place from `place`."""
        if self._repos and self._repos in path.parents:
            inside = path.relative_to(self._repos).parts
            if len(inside) > 1 or path.is_dir():
                return _join(*inside)
        for root, name in self._roots:
            if path == root or root in path.parents:
                inside = path.relative_to(root).parts
                return _join(*(self._in_ticket(root, name, inside) or (name, *inside)))
        if self._data and (path == self._data or self._data in path.parents):
            return _join(DATA_HEAD, *path.relative_to(self._data).parts)
        if self._home and (path == self._home or self._home in path.parents):
            return _join(USER_HEAD, *path.relative_to(self._home).parts)
        return None

    def _in_ticket(self, root: Path, workspace: str, inside: tuple[str, ...]) -> tuple[str, ...] | None:
        """The same folders `_walk` finds: on a shelf, under grouping folders that aren't hidden."""
        if not inside or inside[0] not in STATUS_DIRS:
            return None
        for at in range(1, min(len(inside), MAX_GROUPING_DEPTH + 2)):
            folder = normalize_path(inside[at])
            if folder.startswith("."):
                return None
            if TICKET_FOLDER_RE.match(folder):
                # What has something inside is a folder; the last name may be a file that only looks like a ticket.
                is_folder = at < len(inside) - 1 or root.joinpath(*inside[:at + 1]).is_dir()
                code = self._code(workspace, folder) if is_folder else None
                return (folder[:6], *inside[at + 1:]) if code and folder.startswith(code) else None
        return None


def _join(head: str, *rest: str) -> str:
    return normalize_path("@" + PurePath(head, *rest).as_posix())


class _Resolver:
    def __init__(self, repos_path: Path | None, workspaces: list[WorkspaceRef],
                 data_path: Path | None, codes: Mapping[str, str | None] | None = None,
                 for_shell: bool = False):
        self.repos_path = repos_path
        self.data_path = data_path
        self.home_path = user_data_path()
        self.workspaces = workspaces
        self.workspace_folders = {w.name: w.folder for w in workspaces}
        # name → its own `ticket-code`; read from every `INDEX.md` unless given.
        self._codes: Mapping[str, str | None] | None = codes
        self.scanned = codes is not None
        # A shell asks about every row of a folder at once and shows no branches:
        # the shelves are walked once per ticket, and no `INDEX.md` is read.
        self._for_shell = for_shell
        self._folders: dict[str, list[tuple[Path, list[str]]]] = {}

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
        if head == USER_HEAD and self.home_path is not None:
            return self._finish(res, head, self.home_path, rest)

        base = find_base(head, self.repos_path, self.workspace_folders)
        match = TICKET_NUMBER_RE.fullmatch(head)
        if base is not None and match is not None:
            owners = [w for w in self.workspaces if self._code_of(w) == match.group(1)]
            if owners:
                owner_names = ", ".join(w.name for w in owners)
                return _fail(
                    res,
                    "ambiguous_head",
                    f"`@{head}` matches both folder `{base}` and ticket code `{match.group(1)}` "
                    f"(owned by {owner_names}). Rename the conflicting folder so ticket numbers stay unambiguous.",
                )
        if base is not None:
            return self._finish(res, head, base, rest)

        if match:
            return self._resolve_ticket(res, head, match.group(1), rest)

        return _fail(res, "unknown_head", self._unknown_head_message(head))

    # --- tickets ---

    def _resolve_ticket(self, res: Resolution, number: str, code: str, rest: str) -> Resolution:
        owners = [w for w in self.workspaces if self._code_of(w) == code]

        if len(owners) > 1:
            names = ", ".join(w.name for w in owners)
            return _fail(res, "ticket_code_conflict",
                         f"ticket code {code} is declared by multiple projects: "
                         f"{names}. Remove it from all but one.")

        if not owners:
            return self._unregistered_code(res, number, code)

        owner = owners[0]
        if number not in self._folders:
            try:
                self._folders[number] = find_ticket_folders(Path(owner.folder), number, strict=True)
            except OSError as error:
                return _fail(
                    res,
                    "shelf_unavailable",
                    f"could not read the ticket folders of {owner.name}: {error}. "
                    "Try again once all ticket shelves (work, backlog, archive) are available.",
                )
        found = self._folders[number]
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
        if not self._for_shell:
            res.branch_lines = self._branch_lines(number, folder)
        return self._finish(res, number, folder, rest)

    def _branch_lines(self, number: str, folder: Path) -> list[str]:
        """The ticket's branches and worktrees, as every answer about a ticket shows them."""
        # Imported here: `services.tickets` imports this module.
        from duet.core.services.tickets.branch_info import BranchFields, block_lines
        from duet.core.services.tickets.frontmatter import Frontmatter
        try:
            text = (folder / "INDEX.md").read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError):
            return []
        return block_lines(number, BranchFields.of(Frontmatter.parse(text)), self.repos_path)

    def _unregistered_code(self, res: Resolution, number: str, code: str) -> Resolution:
        hits = []
        for w in self.workspaces:
            try:
                found = find_ticket_folders(Path(w.folder), number, strict=True)
            except OSError as error:
                return _fail(
                    res,
                    "shelf_unavailable",
                    f"could not read the ticket folders of {w.name}: {error}. "
                    "Try again once all ticket shelves (work, backlog, archive) are available.",
                )
            if found:
                hits.append((w, found))
        head = f"no project has ticket code {code}."

        if not hits:
            return _fail(res, "ticket_code_unregistered",
                         f"{head} No project has a ticket folder {number}_* either "
                         f"(checked work, backlog, and archive).")

        if len(hits) > 1:
            lines = ", ".join(f"{w.name} (`{found[0][0]}`)" for w, found in hits)
            return _fail(res, "ticket_code_unregistered",
                         f"{head} A folder {number}_* exists in several projects: "
                         f"{lines}. Only one project can own a code: ask the user "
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
                         f"moved or its drive may not be mounted; if it moved, run `{hints.scan()}`.")
        try:
            target = join_under(base, rest)
        except AtPathError as e:
            return _fail(res, e.code, f"the path escapes `@{head}`.")
        res.absolute, res.base, res.head = target, base, head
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
        if self.home_path is not None:
            candidates.append(USER_HEAD)
        if self.repos_path is not None and self.repos_path.is_dir():
            with os.scandir(self.repos_path) as entries:
                candidates += [e.name for e in entries if e.is_dir()]
        lowered = head.casefold()
        close = sorted({normalize_path(n) for n in candidates if normalize_path(n).casefold() == lowered})
        message = (f"`@{head}` is not `@{DATA_HEAD}`, `@{USER_HEAD}`, a project, a repo, "
                   f"or a ticket number. A project "
                   f"name must match the name Duet registers exactly; a ticket number is "
                   f"the 3-letter ticket code followed by 3 characters, e.g. DUE009 "
                   f"or DUEX01.")
        if close:
            message += " Did you mean " + ", ".join(f"`@{n}`" for n in close) + "?"
        else:
            from duet.core.services.agent_build import discover_agents
            agents = discover_agents(self.workspace_folders, strict=False)
            matched_agent = next(
                (spec for spec in agents.values() if normalize_path(spec.name).casefold() == lowered),
                None,
            )
            if matched_agent is not None:
                message += (
                    f" Hint: `{matched_agent.name}` is a Duet agent, not a project folder. "
                    f"Its instruction bundle is `{matched_agent.bundle_ref}` and its prompt source is "
                    f"`{matched_agent.prompt_ref}` (agent `INDEX.md` was retired into the agent prompt "
                    f"and project `INDEX.md`; use `{hints.hint('project_tree', 'duet project list')}` to list projects)."
                )
        return message


def find_ticket_folders(
    workspace_folder: Path, number: str, *, strict: bool = False
) -> list[tuple[Path, list[str]]]:
    """Find folders named `<number>` or `<number>_*` in a workspace's status dirs.

    Returns `(folder, parts)` pairs, where `parts` is the path from the
    workspace folder (`["archive", "2026", "09"]`) without the ticket itself.
    Never descends into another ticket's folder: a ticket's materials are not
    a place where other tickets of the workspace live.
    """
    return [
        (folder, parts)
        for folder, parts, name in list_ticket_folders(workspace_folder, strict=strict)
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
    """`Task DUE002, closed (archived September 2026). Owner project: DuetLab.`"""
    word = TICKET_TYPE_BY_LETTER.get(ticket.letter, UNKNOWN_TICKET_TYPE)
    state = STATE_LABELS[ticket.state]
    if ticket.state == "closed" and ticket.archive_month:
        year, month = ticket.archive_month
        state = f"closed (archived {MONTHS[month - 1]} {year})"
    return f"{word} {ticket.number}, {state}. Owner project: {ticket.owner}."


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
