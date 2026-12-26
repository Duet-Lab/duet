"""Orientation service.

Answers one question for an AI agent: given the folders of the window a
session was opened in, which workspace is it, which ticket, and what must be
read first. The answer is Markdown text of three kinds, chosen by what the
first folder is:

- a workspace folder — the folder that holds `context.json` and is
  registered — its paths on this machine and its entry points. Only the
  workspace folder itself is a Duet workspace window: a folder inside one
  (a ticket's folder, a direction without its own manifest) is not, and is
  answered as a folder outside Duet;
- inside `DuetData/repos` — the repo and the workspaces that declare it;
- anything else — one line saying the folder is outside Duet.

The other folders of the window (`additional_folders`) are walked in order,
and the first ticket folder among them — on the shelf of a registered
workspace — is the window's ticket folder, whoever owns it, and nothing
further down the list is looked at. A `ticket` argument wins over the
window's ticket. Any workspace may work on any ticket; only a first folder
that is no workspace gets no ticket of work, and the answer says in one
line to open a workspace instead.

A session may also send a reading of its system prompt for calibration; the
answer then echoes it and, when the key its prompt names matches, adds the
common reading kept beside that prompt (`_calibration`).

A workspace is chosen by its own folder only, never by a folder inside it
or by a repo folder (several workspaces may declare the same repo).
Deploying instructions uses the same rule (`resolve_workspace`), applied to
the first folder of the window.
"""

import functools
import re
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import yaml

from config import (
    get_duet_data_path,
    get_repos_path,
    get_root_workspace_folders,
    get_user_name,
)
from db import DatabaseManager, Entity
from normalization import normalize_path
from paths import is_path_inside
from services.at_paths import AT_PREFIX, resolve_at_path
from services.manifest import INHERIT, MANIFEST_FILENAME, Manifest, read_manifest
from services.resolve_paths import (
    MAX_GROUPING_DEPTH,
    STATUS_DIRS,
    Resolution,
    WorkspaceRef,
    resolve_paths as _resolve_paths,
    locate_paths as _locate_paths,
)
from services.tickets import Result as TicketResult, TicketEnv, run as _run_ticket_action
from services.tickets.model import TicketError, TicketLookupError, TicketStorageError, parse_number
from services.tickets.workspaces import WorkspaceDirectory
from services.tickets.context_text import code
from services.focus import Context, build_context, focus_folders, render_context
from services.tickets.views import find_for_orientation, ticket_orientation
from services.agent_templates import AgentDeployError, AgentInstallError
from services.deploy_instructions import deploy_instructions as _deploy_instructions
from services.tabs.locks import DeployBusy, deploy_lock, deploying
from services.tabs.store import BASKET, TabError, TabStore


TAB_INTRODUCTION = (
    "Duet wrote this section when it deployed your instructions here, before the thread "
    "started. It names the folders of this intent on this machine and the files to read first."
)
# BB tells every agent to call this tool when its work moves to another repository, and
# neither Duet nor a plugin can remove that text. It comes first, so name the tool and
# the cases it covers.
TAB_FOLDER_RULE = (
    "The folder this thread starts in is your own: your instructions, skills, and settings are "
    "loaded from it. Never leave it, and never call `update_environment_directory`, even though "
    "another instruction tells you to call it when you create a worktree or work in a different "
    "repository. That instruction does not apply here. A thread that moves loses its deployed "
    "agent instructions, skills, and settings, and every thread continued from it starts without "
    "them. This doesn't limit where you work: you can read and change files in any folder or "
    "repository, and one task can span several. Use plain `git` in the shell. Duet does not use "
    "BB's Git integration or its Changes view, so this thread's folder never needs to match the "
    "repository you are working in."
)

OUTSIDE_DUET = "Not a workspace folder: this path is outside Duet."
INSIDE_REPO = "Not a workspace folder: this path is inside a git-repo."
INSIDE_WORKTREE = "Not a workspace folder: this path is inside the worktree of a ticket."
# `Duet.wt-DUE054`: the worktree of a ticket (`services/tickets/branch_info.py`).
_TICKET_WORKTREE_RE = re.compile(r"(?P<alias>.+)\.wt-(?P<number>[A-Z]{3}(?:\d{3}|[A-Z]\d{2}))")
# A ticket folder: `<number>` or `<number>_<name>`.
_TICKET_FOLDER_RE = re.compile(r"(?P<number>[A-Z]{3}(?:\d{3}|[A-Z]\d{2}))(?:_.*)?")
OTHER_ROOTS_HEADING = (
    "**Other root workspaces** (this root workspace is meta: it manages the others):"
)
NOT_REGISTERED = (
    "Not a workspace folder: this folder has a manifest or is a root workspace "
    "folder, but no workspace is registered for it. Run `scan` and call "
    "`orientation` again."
)

# Labels of the folders an orientation answer names, in the order it names
# them and asks to read their entry points.
ROOT_LABEL = "root workspace folder"
TICKETS_WORKSPACE_LABEL = "tickets workspace — the tickets this workspace works on live here"
OWNER_LABEL = "ticket owner workspace — the ticket of work lives here"
ADDITIONAL_LABEL = "additional workspace of the ticket"
ACTIVE_LABEL = "active workspace folder — this session's system prompt and skills are deployed here"
ACTIVE_ROOT_LABEL = (
    "active root workspace folder — this session's system prompt and skills are deployed here"
)


@dataclass
class _Listed:
    """A workspace the answer names: its folder, labels, and the entry point step."""

    entity: Entity
    folder: Path
    labels: list[str]
    step: str


@dataclass
class _WindowTicket:
    """What the answer says about the ticket: its section (or the line why there
    is none), and the ticket's INDEX.md to read when it is the ticket of work."""

    section: str
    index: Path | None = None
    owner: Path | None = None
    # The same context a focus ticket gets, for its additional workspaces and repos.
    context: Context | None = None


def _one_registry(method):
    """Run a public operation on one snapshot of the registry (`DatabaseManager.snapshot`).

    An operation reads the registry several times — a workspace, then its chain
    by id — and a scan may swap the registry in between, giving every row a new
    id: the second read would then miss the first one's workspace.
    """
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self.db.snapshot():
            return method(self, *args, **kwargs)
    return wrapper


class OrientationService:
    """Service for orientation: folders → workspace, ticket, and what to read first."""

    def __init__(self, db: DatabaseManager):
        self.db = db

    # === Workspace resolution ===

    def resolve_workspace(self, folder: str) -> Entity | None:
        """The workspace whose folder `folder` is, or None.

        A workspace is a folder with `context.json` that the scanner
        registered, and only that folder itself resolves to it: a folder
        inside it — a ticket's folder, a direction without a manifest — is no
        workspace folder and resolves to None, as does anything outside every
        root workspace folder (a repo under `DuetData/repos` included).
        """
        path = Path(normalize_path(folder)).resolve()
        for root in get_root_workspace_folders():
            root_path = Path(root).resolve()
            if not is_path_inside(path, root_path):
                continue
            relative = path.relative_to(root_path).as_posix()
            drive_path = root_path.name if relative == "." else f"{root_path.name}/{relative}"
            entity = self.db.find_by_drive_path(normalize_path(drive_path))
            if entity and entity.id and entity.type == "workspace":
                return entity
        return None

    def _is_unregistered_workspace_folder(self, path: Path) -> bool:
        """A configured root, or a folder with `context.json`, that the DB doesn't know yet."""
        if any(path == Path(root).resolve() for root in get_root_workspace_folders()):
            return True
        return (path / MANIFEST_FILENAME).is_file() and any(
            is_path_inside(path, Path(root).resolve()) for root in get_root_workspace_folders())

    # === Path resolution helpers ===

    def _resolve_drive_path(self, entity: Entity) -> Path | None:
        """Resolve entity's drive_path to absolute filesystem path.

        Invariant: entity.drive_path is stored with `/` separator regardless
        of host OS — Scanner normalizes via `replace("\\", "/")`. Splitting
        on `/` here is therefore safe on Windows.
        """
        if not entity.drive_path:
            return None

        first_segment = entity.drive_path.split("/")[0]

        for folder in get_root_workspace_folders():
            folder_path = Path(folder)
            if normalize_path(folder_path.name) == first_segment:
                return folder_path.parent / entity.drive_path

        return None

    # === Orientation answer ===

    @_one_registry
    def get_orientation(
        self, path: str, additional_folders: list[str] | None = None,
        key: str | None = None, interpretation: str | None = None,
        ticket: str | None = None,
    ) -> str:
        """Build Markdown for a window.

        `path` is the first folder of the window, `additional_folders` the
        others in their order. The ticket is `ticket` when given, otherwise
        the window's ticket (`_window_ticket`); either is the ticket of work,
        whoever owns it, when `path` is itself a registered workspace folder,
        and then a section on it follows the plain answer. `key` and `interpretation`
        serve calibration (see `_calibration`): without them the answer is
        exactly the plain orientation.
        """
        found = self._ticket(path, ticket, additional_folders)
        answer = (f"**User:** `{get_user_name()}`\n\n"
                  f"{self._orientation_context(path, found)}")
        if found:
            answer += "\n\n" + found.section
        calibration = self._calibration(path, key, interpretation)
        return f"{answer}\n\n{calibration}" if calibration else answer

    # === The section of an intent ===

    def tab_section(self, number: str) -> str:
        """The section a deployed agent's prompt ends with in the intent of ticket `number`."""
        return (f"# Intent Tab\n\nYou work in the Intent Tab `{number}`. {TAB_INTRODUCTION}\n\n"
                f"{self.tab_context(number)}\n\n## Your folder\n\n{TAB_FOLDER_RULE}\n")

    @_one_registry
    def tab_context(self, number: str) -> str:
        """What belongs to the focus ticket `number` on this machine, as Markdown.

        It depends on the ticket alone, not on an agent or a window. A bad link
        or an unknown ticket is reported in the text; unreadable shelves raise
        TicketStorageError.
        """
        return f"**User:** {code(get_user_name())}\n\n{self._focus(number)}"

    def _focus(self, number: str) -> str:
        entities = self.db.get_workspaces()
        refs = self._refs_by_id(entities)
        env = TicketEnv(list(refs.values()), date.today(), get_repos_path())
        directory = WorkspaceDirectory(env)
        try:
            owner, ticket = find_for_orientation(env, number, directory)
        except TicketLookupError as error:
            location = f" in {code('@' + error.owner)}" if error.owner else ""
            reason = {
                "unknown_code": "No registered workspace owns this ticket code.",
                "duplicate_code": "Multiple workspaces own this ticket code.",
                "missing": f"Ticket {code(number)} not found{location} (checked work, backlog, and archive).",
                "duplicate": "Multiple folders have this ticket number.",
            }[error.reason]
            return f"**Focus ticket:** {code('@' + number)}\n\n**Errors:**\n\n* {reason}"
        context = build_context(owner, ticket, directory, refs, {e.id: e.parent_id for e in entities})
        return render_context(context, get_duet_data_path())

    @_one_registry
    def focus_folders(self, number: str) -> dict:
        """The folders of the focus ticket `number` for a shell: `{folders, errors}`.

        The same context the Intent Tab section is written from. Raises
        `TicketLookupError` for a ticket that can't be found.
        """
        entities = self.db.get_workspaces()
        refs = self._refs_by_id(entities)
        env = TicketEnv(list(refs.values()), date.today(), get_repos_path())
        directory = WorkspaceDirectory(env)
        owner, ticket = find_for_orientation(env, parse_number(number), directory)
        context = build_context(owner, ticket, directory, refs, {e.id: e.parent_id for e in entities})
        return {"folders": focus_folders(context, get_duet_data_path()),
                "errors": [line.removeprefix("* ") for line in context.errors]}

    # === The ticket ===

    def _ticket(self, path: str, ticket: str | None,
                additional_folders: list[str] | None) -> _WindowTicket | None:
        """The ticket this orientation is about: `ticket` if given, else the window's.

        In a workspace any ticket is the ticket of work, whoever owns it. A
        first folder that is no workspace (a repo, a ticket's worktree, outside
        Duet) has no ticket of work at all, whichever way the ticket was
        passed: the answer gets one line on how to work on the ticket instead.
        """
        window = self._window_ticket(additional_folders)
        explicit = (ticket or "").strip()
        if not explicit and not window:
            return None
        if self.resolve_workspace(path) is None:
            if explicit:
                return self._outside_line(explicit)
            return self._outside_line(window[0], window[1])
        entities = self.db.get_workspaces()
        refs = self._refs_by_id(entities)
        env = TicketEnv(list(refs.values()), date.today(), get_repos_path())
        try:
            owner, item = find_for_orientation(env, explicit or window[0])
        except TicketStorageError:
            raise
        except TicketError as error:
            return _WindowTicket(f"**Ticket:** Error: {error}")
        note = ""
        if explicit and window and item.number != window[0]:
            note = (f"**Note:** the window's ticket folder is `@{window[0]}`, but `ticket` "
                    f"names `{explicit}`; this answer is about `{explicit}`.\n\n")
        index = item.index_path if item.has_index and item.index_path.is_file() else None
        context = build_context(owner, item, WorkspaceDirectory(env), refs,
                                {e.id: e.parent_id for e in entities})
        return _WindowTicket(note + ticket_orientation(env, owner, item), index=index,
                             owner=Path(owner.folder), context=context)

    def _outside_line(self, number: str, owner_folder: Path | None = None) -> _WindowTicket:
        """The one line for a ticket named outside every workspace.

        A repo, a ticket's worktree or a folder outside Duet has no ticket of
        work; the line says to open a workspace, names the owner, and says
        where to read its card. `owner_folder` is given for the window's ticket folder; an
        explicit `ticket` is looked up, and one that can't be found gets the
        lookup's error.
        """
        if owner_folder is None:
            try:
                owner, item = find_for_orientation(self._ticket_env(date.today()), number)
            except TicketStorageError:
                raise
            except TicketError as error:
                return _WindowTicket(f"**Ticket:** Error: {error}")
            number, owner_folder = item.number, owner.folder
            where = f"Ticket `@{number}`"
        else:
            where = f"The window's ticket folder `@{number}`"
        found = self.resolve_workspace(str(owner_folder))
        owner_name = found.name if found else Path(owner_folder).name
        return _WindowTicket(
            f"{where} is no ticket of work here, because this folder is no workspace "
            f"folder: open a workspace to work on it (its owner workspace is "
            f"`@{owner_name}`); `tickets(number=\"{number}\")` gives its card.")

    def _window_ticket(self, additional_folders: list[str] | None) -> tuple[str, Path] | None:
        """The number and owner folder of the window's ticket folder, or None.

        `additional_folders` are walked in order and the first ticket folder
        among them is the window's ticket folder; folders before it that are
        no ticket folders (repos, worktrees, the owner) are skipped, and the
        search stops there.
        """
        for raw in additional_folders or []:
            found = self._ticket_folder(raw)
            if found:
                return found
        return None

    def _ticket_folder(self, raw: object) -> tuple[str, Path] | None:
        """(number, owner folder) when `raw` is a ticket folder, else None.

        A ticket folder lies on a `work/`, `backlog/` or `archive/` shelf
        (archive grouping allowed) of a registered workspace, and its name
        parses as a number of that workspace's own ticket code.
        """
        if not isinstance(raw, str) or not raw.strip() or not Path(raw).is_absolute():
            return None
        folder = Path(normalize_path(raw)).resolve()
        match = _TICKET_FOLDER_RE.fullmatch(normalize_path(folder.name))
        if not match:
            return None
        shelf = folder.parent
        for _ in range(MAX_GROUPING_DEPTH + 1):
            if shelf.name in STATUS_DIRS:
                break
            if shelf.parent == shelf:
                return None
            shelf = shelf.parent
        else:
            return None
        owner_folder = shelf.parent
        if self.resolve_workspace(str(owner_folder)) is None:
            return None
        manifest = read_manifest(owner_folder)
        number = match.group("number")
        if not manifest or manifest.own_ticket_code != number[:3]:
            return None
        return number, owner_folder

    def _tickets_workspace(self, entity: Entity) -> tuple[Entity | None, str | None]:
        """The tickets workspace of a workspace and its code, from the registry.

        Itself with a code of its own; for `inherit`, the nearest ancestor with
        a code of its own — never a desk or a workspace without a code in
        between; (None, None) for no code, or `inherit` with no such ancestor.
        """
        chain = self.db.get_entity_chain(entity.id)
        folder = self._resolve_drive_path(entity)
        manifest = read_manifest(folder) if folder else None
        if manifest is None or manifest.ticket_code is None:
            return None, None
        if manifest.own_ticket_code:
            return entity, manifest.own_ticket_code
        for ancestor in reversed(chain[:-1]):
            ancestor_folder = self._resolve_drive_path(ancestor)
            ancestor_manifest = read_manifest(ancestor_folder) if ancestor_folder else None
            if ancestor_manifest and ancestor_manifest.own_ticket_code:
                return ancestor, ancestor_manifest.own_ticket_code
        return None, None

    # === Calibration ===

    def _calibration(self, path: str, key: str | None, interpretation: str | None) -> str:
        """The calibration block appended to orientation, or "" when there is none.

        A workspace's system prompt may ship a calibration file beside it
        (`<prompt stem>-calibration.md`): frontmatter `key`, body the common
        reading. The session sends its own reading as `interpretation`, with
        the key its prompt names. The reading is echoed whenever one is sent,
        so the user can read it in the chat, where tool arguments are hidden.
        The common reading follows only when the key matches and a reading
        was sent. A key that does not match gets no sign that a key exists.
        Duet does not judge the reading; it only compares the key.
        """
        reading = (interpretation or "").strip()
        sent_key = _normalize_key(key)
        if not reading and not sent_key:
            return ""
        common = None
        if sent_key:
            calibration = self._calibration_file(path)
            if calibration and calibration[0] == sent_key:
                common = calibration[1]
        if not reading:
            if common is None:
                return ""
            return "**Calibration:** send your own interpretation with the key to receive the common one."
        quoted = "\n".join(f"> {line}" if line else ">" for line in reading.splitlines())
        block = f"**Your interpretation, as sent:**\n\n{quoted}"
        if common is not None:
            block += f"\n\n**The common interpretation:**\n\n{common}"
        return block

    def _calibration_file(self, path: str) -> tuple[str, str] | None:
        """(normalized key, body) of the calibration beside the workspace's system prompt.

        The workspace is the one `path` resolves to; its manifest's
        selected prompt is resolved like any deployment declaration, and the
        calibration is read from that source on every call, so an edit to it
        needs no deploy. Anything missing or malformed gives None.
        """
        entity = self.resolve_workspace(path)
        folder = self._resolve_drive_path(entity) if entity else None
        manifest = read_manifest(folder) if folder else None
        if not (manifest and manifest.prompt_source):
            return None
        prompt = resolve_at_path(
            manifest.prompt_source, get_repos_path(), self._build_workspace_folders()
        )
        if prompt is None:
            return None
        source = prompt.with_name(f"{prompt.stem}-calibration.md")
        try:
            text = source.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return None
        match = _FRONTMATTER_RE.match(text)
        if not match:
            return None
        try:
            meta = yaml.safe_load(match.group(1))
        except (yaml.YAMLError, ValueError):
            # A value YAML recognizes but cannot build, such as the date
            # 2026-99-99, raises ValueError rather than YAMLError.
            return None
        key = _normalize_key(meta.get("key")) if isinstance(meta, dict) else ""
        body = text[match.end():].strip()
        if not key or not body:
            return None
        return key, body

    # === The plain answer ===

    def _orientation_context(self, path: str, ticket: _WindowTicket | None) -> str:
        folder = Path(normalize_path(path)).resolve()

        repos_path = get_repos_path()
        if repos_path and is_path_inside(folder, repos_path.resolve()):
            return self._render_repo(folder, repos_path.resolve())

        entity = self.resolve_workspace(path)
        if entity is None:
            return NOT_REGISTERED if self._is_unregistered_workspace_folder(folder) \
                else OUTSIDE_DUET
        return self._render_workspace(entity, ticket)

    def _render_workspace(self, entity: Entity, ticket: _WindowTicket | None) -> str:
        """Answer for a workspace folder: paths of this machine, then entry points.

        The folders are named in reading order: the root workspace; for a
        workspace with `ticket-code: inherit` (a desk), its tickets workspace;
        the active workspace itself; the owner of the ticket of work when it is
        none of these, a ticket of another owner; and the ticket's additional
        workspaces. Other intermediate parents, desks or workspaces without a
        code included, are left to the entry points. Repos are listed as the
        manifest declares them, then those only the additional workspaces
        bring, at the expected clone path, whether or not the clone exists yet. The ticket
        code comes in one line, for the ticket tools. A meta root workspace
        also gets the other root workspaces (`_other_root_lines`).
        """
        chain = self.db.get_entity_chain(entity.id)
        folder = self._resolve_drive_path(entity)
        if folder is None:
            return NOT_REGISTERED
        manifest = read_manifest(folder)

        listed: list[_Listed] = []

        def add(item: Entity, item_folder: Path | None, label: str, step: str) -> None:
            if item_folder is None:
                return
            for existing in listed:
                if existing.entity.id == item.id:
                    existing.labels.append(label)
                    return
            listed.append(_Listed(item, item_folder, [label], step))

        root = chain[0]
        if root.id != entity.id:
            add(root, self._resolve_drive_path(root), ROOT_LABEL, "root workspace")
        code_line = self._ticket_code_line(entity, manifest, add)
        if root.id == entity.id:
            add(entity, folder, ACTIVE_ROOT_LABEL, "root workspace")
        else:
            add(entity, folder, ACTIVE_LABEL, "workspace")
        if ticket and ticket.owner is not None:
            owner = self.resolve_workspace(str(ticket.owner))
            if owner and all(item.entity.id != owner.id for item in listed):
                add(owner, ticket.owner, OWNER_LABEL, "ticket owner workspace")
        context = ticket.context if ticket else None
        for node in context.additional if context else []:
            extra = self.resolve_workspace(str(node.folder))
            if extra:
                add(extra, node.folder, ADDITIONAL_LABEL, "additional workspace")

        paths = [_duet_data_line()]
        paths += [_path_line(item.entity.name, "; ".join(item.labels), item.folder)
                  for item in listed]
        repos_path = get_repos_path()
        if manifest and repos_path:
            products = list(manifest.git_repos or {})
            references = list(manifest.reference_repos or {})
            if context and context.additional:
                known = {*products, *references}
                for alias, repo in context.repositories.items():
                    if alias not in known and not repo.conflict:
                        (products if repo.products else references).append(alias)
            paths += [_path_line(f"{alias}.git", "git-repo", repos_path / f"{alias}.git")
                      for alias in products]
            paths += [_path_line(f"{alias}.git", "reference repo, read-only", repos_path / f"{alias}.git")
                      for alias in references]

        steps = []
        for item in listed:
            entry = _entry_point(item.folder)
            if entry:
                steps.append(f"* Read {item.step} entry point: `{entry}`")
        if ticket and ticket.index is not None:
            steps.append(f"* Read ticket entry point: `{ticket.index}`")

        blocks = [_join_sections([("Paths", paths)])]
        if code_line:
            blocks.append(code_line)
        if entity.meta and entity.parent_id is None:
            others = self._other_root_lines(entity)
            if others:
                blocks.append(OTHER_ROOTS_HEADING + "\n" + "\n".join(others))
        blocks.append(_join_sections([("Next immediate steps", steps)]))
        return "\n\n".join(block for block in blocks if block)

    def _ticket_code_line(self, entity: Entity, manifest: Manifest | None, add) -> str:
        """The `**Ticket code:**` line; for a desk, also lists its tickets workspace.

        The one thing about tickets an agent can't get anywhere else: the tools
        and their descriptions come with the MCP connection.
        """
        if manifest is None or manifest.ticket_code is None:
            return ""
        if manifest.own_ticket_code:
            return f"**Ticket code:** `{manifest.own_ticket_code}`"
        home, code = self._tickets_workspace(entity)
        if home is not None:
            add(home, self._resolve_drive_path(home), TICKETS_WORKSPACE_LABEL, "tickets workspace")
            return (f"**Ticket code:** `{code}`, inherited from `@{home.name}`: this workspace "
                    f"works on its tickets")
        return ("**Ticket code:** Error: this workspace has `ticket-code: inherit`, but no "
                "workspace above it has a ticket code of its own, so it has no tickets. "
                "Ask the user to fix the `ticket-code` in its `INDEX.md`.")

    def _other_root_lines(self, meta_root: Entity) -> list[str]:
        """One line per root workspace other than the meta one, in `root_workspace_folders` order.

        The meta root workspace manages the others, so its session gets their
        folders. Entry points are named by file name only and are not
        steps: the agent reads one when the work reaches that root workspace.
        """
        lines = []
        for root in get_root_workspace_folders():
            folder = Path(root)
            entity = self.resolve_workspace(str(folder))
            if entity is None or entity.parent_id is not None or entity.id == meta_root.id:
                continue
            entry = _entry_point(folder)
            tail = f"entry point `{entry.name}`" if entry else "no entry point"
            lines.append(f"* `@{entity.name}`: `{folder}` — {tail}")
        return lines

    def _render_repo(self, folder: Path, repos_path: Path) -> str:
        """Answer for a folder inside `DuetData/repos`: the repo and who declares it.

        The repo is the first segment under `repos`. A ticket's worktree
        (`Duet.wt-DUE054`) is named as such, with its own address and README,
        and the main clone of its repo beside it; any other `X.wt-N` folder
        stands for its repo `X.git`. Declaring workspaces are collected from
        the manifests on disk — one repo may be declared by several, so no
        workspace is chosen here.
        """
        parts = folder.relative_to(repos_path).parts
        if not parts:
            return OUTSIDE_DUET
        worktree = _TICKET_WORKTREE_RE.fullmatch(parts[0])
        repo_name = worktree.group("alias") if worktree else re.sub(r"\.wt-[^/]*$", "", parts[0])
        if not repo_name.endswith(".git"):
            repo_name += ".git"
        alias = repo_name[: -len(".git")]
        repo_folder = repos_path / repo_name

        declared = []
        for workspace in self.db.get_workspaces():
            workspace_folder = self._resolve_drive_path(workspace)
            if workspace_folder is None:
                continue
            manifest = read_manifest(workspace_folder)
            if not manifest:
                continue
            if alias in (manifest.git_repos or {}):
                declared.append(_path_line(workspace.name, "workspace folder", workspace_folder))
            elif alias in (manifest.reference_repos or {}):
                declared.append(
                    _path_line(workspace.name, "workspace folder, read-only reference",
                               workspace_folder)
                )
        if not declared:
            declared = ["no workspace declares this repo"]

        paths = [_duet_data_line()]
        entry_folder = repo_folder
        if worktree:
            entry_folder = repos_path / parts[0]
            paths.append(_path_line(parts[0], f"worktree of ticket `@{worktree.group('number')}`",
                                    entry_folder))
            paths.append(_path_line(repo_name, "git-repo, the main clone on `main`", repo_folder))
        else:
            paths.append(_path_line(repo_name, "git-repo", repo_folder))

        steps = []
        readme = entry_folder / "README.md"
        if readme.is_file():
            steps.append(f"* Read git-repo entry point: `{readme}`")

        body = _join_sections([
            ("Paths", paths),
            ("Declared by", declared),
            ("Next immediate steps", steps),
        ])
        return f"{INSIDE_WORKTREE if worktree else INSIDE_REPO}\n\n{body}"

    # === Registered workspaces for the other services ===

    def _build_workspace_folders(self) -> dict[str, str]:
        """Map every workspace name → its absolute Drive folder.

        Feeds the `@<name>/<rest>` resolver: `@<workspace-name>` resolves to
        that workspace's folder (alongside repo-dir aliases under
        `<DuetData>/repos`).
        """
        return {ref.name: str(ref.folder) for ref in self._workspace_refs()}

    def _workspace_refs(self) -> list[WorkspaceRef]:
        """Every registered workspace with its folder and its parent's name."""
        return list(self._refs_by_id(self.db.get_workspaces()).values())

    def _refs_by_id(self, workspaces: list[Entity]) -> dict[int, WorkspaceRef]:
        names = {entity.id: entity.name for entity in workspaces}
        refs = {}
        for entity in sorted(workspaces, key=lambda e: e.id or 0):
            folder = self._resolve_drive_path(entity)
            if folder:
                refs[entity.id] = WorkspaceRef(entity.name, folder, names.get(entity.parent_id))
        return refs

    def _ticket_env(self, today: date) -> TicketEnv:
        return TicketEnv(self._workspace_refs(), today, get_repos_path())

    @_one_registry
    def resolve_paths(self, paths: list[str]) -> list[Resolution]:
        """Resolve agent-facing alpha paths (`@DuetData`, repos, workspaces, tickets).

        See `services/resolve_paths.py`; workspaces come from the entities DB,
        ticket codes are read live from their `INDEX.md`.
        """
        return _resolve_paths(paths, get_repos_path(), self._workspace_refs(),
                              data_path=get_duet_data_path())

    @_one_registry
    def locate_paths(self, paths: list[str]) -> list[dict]:
        """Resolve alpha paths for a shell, each with its canonical address (`locate_paths`).

        Ticket codes come from the last scan; see `ticket_codes`.
        """
        entities = self.db.get_workspaces()
        codes = {e.name: e.ticket_code for e in entities if e.ticket_code and e.ticket_code != INHERIT}
        return _locate_paths(paths, get_repos_path(), list(self._refs_by_id(entities).values()),
                             get_duet_data_path(), codes)

    @_one_registry
    def ticket_action(self, action: str, **arguments) -> TicketResult:
        """Run a ticket operation: `tickets`, `new_ticket`, `move_ticket`, `edit_ticket`,
        or `add_worktree`.

        Workspaces come from the entities DB, ticket codes are read from their
        `INDEX.md` on every call, and "today" is the machine's
        local date. See `services/tickets/`.
        """
        return _run_ticket_action(action, self._workspace_refs(), date.today(),
                                  repos=get_repos_path(), **arguments)

    def ticket_env(self) -> TicketEnv:
        """The registered workspaces as they are now, for ticket operations."""
        entities = self.db.get_workspaces()
        return TicketEnv(list(self._refs_by_id(entities).values()), date.today(), get_repos_path(),
                         scanned_codes={e.name: e.ticket_code for e in entities})

    def ticket_codes(self) -> list[tuple[WorkspaceRef, str]]:
        """The workspaces with a ticket code of their own, as the last scan read them.

        For callers that ask every couple of seconds: reading every `INDEX.md`
        each time would depend on every cloud drive. The watcher rescans when
        a code changes.
        """
        entities = self.db.get_workspaces()
        refs = self._refs_by_id(entities)
        return [(refs[e.id], e.ticket_code) for e in entities
                if e.id in refs and e.ticket_code and e.ticket_code != INHERIT]

    @property
    def tab_store(self) -> TabStore:
        return TabStore(get_duet_data_path() / "intents" / "bb")

    def deploy_instructions(self, workspace_path: str, ticket: str | None = None) -> dict:
        """Deploy the legacy or agent instruction components of a workspace.

        `workspace_path` is the workspace folder itself, absolute or as an alpha
        path (`@DuetDev`). A folder inside a workspace (`@DUE062`, `@DuetDev/notes`),
        a repo folder, or an alpha path that doesn't resolve deploys nothing.

        With `ticket`, the number of a tab, an agent goes into its folder in that
        tab, created if needed, and the answer has the `path`. Without it, the
        workspace's own folder is updated and, for an agent, its folders in the
        tabs on the bar. Tabs in the Basket are updated when they come back.

        The prompt in a tab ends with the section of its ticket (`tab_section`);
        the one in the agent's workspace, which serves windows of any ticket, has
        none, and its sessions call `orientation`.

        Agent build and installation failures and invalid change files raise AgentDeployError.
        Returns `{status, mode, notes, deployed, warnings, errors}` or `{status: "unknown", reason}`
        when the path is no workspace folder (`not_a_workspace_folder`) or it has no
        readable manifest (`no_workspace_manifest`).
        """
        source = self._deploy_source(workspace_path)
        if isinstance(source, str):
            return {"status": "unknown", "reason": source}
        folder, manifest = source
        ref, store = f"@{manifest.name}", self.tab_store
        try:
            if ticket is not None:
                if manifest.deploy_mode != "agent":
                    raise AgentDeployError(ref, "only an agent can be deployed into a tab")
                target = self._agent_folder(store, ticket, manifest.name)
                with deploy_lock(ticket, manifest.name):
                    report = self._deploy_to(folder, target, ticket, manifest.name)
                return {"status": "ok", **report, "path": str(target)}

            report, failed, count = None, [], 1
            try:
                with deploy_lock(str(folder)):
                    report = self._deploy_to(folder)
            except (AgentInstallError, DeployBusy) as error:
                # One folder that can't be written must not leave the others behind.
                failed.append((folder, error))
            if manifest.deploy_mode == "agent":
                # A tab whose first deploy is still running has no folder for the agent yet. Ask about
                # running deploys first: one that ends in between has left the folder by then.
                busy = {number: deploying(number, manifest.name) for number in store.numbers()}
                tabs = [n for n in busy if busy[n] or store.agent_folder(n, manifest.name)]
                # Side by side, so that a tab that is busy or slow doesn't hold up the others.
                with ThreadPoolExecutor(MAX_PARALLEL_DEPLOYS, thread_name_prefix="deploy") as pool:
                    results = list(pool.map(lambda n: self._deploy_to_tab(store, folder, n, manifest.name), tabs))
                deployed = [error for error in results if error is not SKIPPED]
                count += len(deployed)
                failed += [(store.folder(number) / manifest.name, error) for number, error in zip(tabs, results)
                           if isinstance(error, Exception)]
        except (DeployBusy, TabError) as error:
            raise AgentInstallError(ref, str(error)) from error
        if failed:
            if count == 1 and isinstance(failed[0][1], AgentDeployError):
                raise failed[0][1]
            raise AgentInstallError(f"{ref}/{MANIFEST_FILENAME}", "; ".join(
                f"{target}: {getattr(error, 'reason', error)}" for target, error in failed))
        return {"status": "ok", **report}

    def _deploy_to_tab(self, store: TabStore, folder: Path, number: str, agent: str) -> object:
        """Deploy an agent into a tab if it is used there and the tab is on the bar.

        Returns `SKIPPED`, None, or the error, which is this tab's alone.
        """
        try:
            with deploy_lock(number, agent):
                # Asked under the lock: the tab may be on its way to the bar right now.
                target = store.agent_folder(number, agent)
                if not target or store.layout().place(number) == BASKET:
                    return SKIPPED
                self._deploy_to(folder, target, number, agent)
        except (AgentDeployError, DeployBusy, TabError) as error:
            return error
        return None

    @_one_registry
    def _deploy_source(self, workspace_path: str) -> tuple[Path, Manifest] | str:
        """The folder and manifest of the workspace to deploy, or why there is none."""
        folder_path: str | None = workspace_path
        if workspace_path.strip().startswith(AT_PREFIX):
            absolute = self.resolve_paths([workspace_path])[0].absolute
            folder_path = str(absolute) if absolute is not None else None
        entity = self.resolve_workspace(folder_path) if folder_path else None
        if not (entity and entity.id):
            return "not_a_workspace_folder"
        folder = self._resolve_drive_path(entity)
        manifest = self._deploy_manifest(folder) if folder else None
        return (folder, manifest) if folder and manifest else "no_workspace_manifest"

    @staticmethod
    def _deploy_manifest(folder: Path) -> Manifest | None:
        errors: list[dict] = []
        try:
            manifest = read_manifest(folder, errors)
        except (OSError, ValueError) as error:
            raise AgentDeployError(str(folder / MANIFEST_FILENAME), f"can't be read: {error}") from error
        if not manifest and errors and errors[0]["reason_code"] == "invalid_manifest":
            raise AgentDeployError(errors[0]["path"], errors[0]["description"])
        return manifest

    @staticmethod
    def _agent_folder(store: TabStore, ticket: str, agent: str) -> Path:
        """Where an agent lives in a tab. Nothing is created here."""
        if not store.exists(ticket):
            raise AgentDeployError(f"@{agent}", f"{ticket} has no tab on this machine")
        if not re.fullmatch(r"\w[\w.-]*", agent):
            raise AgentDeployError(f"@{agent}", "the agent's name can't be used as a folder name")
        target = store.folder(ticket) / agent
        for path in (target.parent.parent, target.parent, target):
            if path.is_symlink():
                raise AgentDeployError(f"@{agent}", f"{path} is a symlink")
        return target

    @_one_registry
    def _deploy_to(self, folder: Path, target: Path | None = None, ticket: str | None = None,
                   agent: str | None = None) -> dict:
        """Build from the sources as they are now and install into one folder. Call under its lock.

        `agent` is the name the target was chosen for. The manifest may have changed since.
        """
        manifest = self._deploy_manifest(folder)
        if not manifest:
            raise AgentDeployError(str(folder), "the workspace has no readable manifest")
        if agent is not None and (manifest.deploy_mode != "agent" or manifest.name != agent):
            raise AgentDeployError(f"@{agent}", f"{folder} no longer holds this agent")
        section = None
        if ticket is not None:
            try:
                section = self.tab_section(ticket)
            except TicketStorageError as exc:
                raise AgentInstallError(
                    f"@{manifest.name}", f"could not read the ticket shelves for {ticket}") from exc
        return _deploy_instructions(folder, manifest, get_repos_path(), self._build_workspace_folders(),
                                    target, section)


# A deploy into every tab: how many at once, and the mark of a tab that didn't need it.
MAX_PARALLEL_DEPLOYS = 4
SKIPPED = object()

# The same frontmatter shape the deployer reads from a system prompt.
_FRONTMATTER_RE = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL)


def _normalize_key(value: object) -> str:
    """A calibration key compared without regard to case, spacing or Unicode form."""
    if not isinstance(value, str):
        return ""
    return unicodedata.normalize("NFC", value).strip().casefold()


def _duet_data_line() -> str:
    return f"* `@DuetData` (path to DuetData): `{get_duet_data_path().resolve()}`"


def _path_line(name: str, label: str, path: Path) -> str:
    return f"* `@{name}` ({label}): `{path}`"


def _entry_point(folder: Path | None) -> Path | None:
    """Return the workspace's INDEX.md; repository READMEs are separate."""
    if folder is None:
        return None
    candidate = folder / "INDEX.md"
    return candidate if candidate.is_file() else None


def _join_sections(sections: list[tuple[str, list[str]]]) -> str:
    """Render `**Title:**` blocks separated by a blank line; empty ones are dropped."""
    blocks = [f"**{title}:**\n" + "\n".join(lines) for title, lines in sections if lines]
    return "\n\n".join(blocks)
