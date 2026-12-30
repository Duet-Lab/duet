"""Orientation service.

Answers one question for an AI agent: given the folders of the window a
session was opened in, which project is it, which ticket, and what must be
read first. The answer is Markdown text of three kinds, chosen by what the
first folder is:

- a project folder — the folder that holds `context.json` and is
  registered — its paths on this machine and its entry points. Only the
  project folder itself is a Duet project window: a folder inside one
  (a ticket's folder, a direction without its own manifest) is not, and is
  answered as a folder outside Duet;
- inside `DuetData/repos` — the repo and the projects that declare it;
- anything else — one line saying the folder is outside Duet.

The other folders of the window (`additional_folders`) are walked in order,
and the first ticket folder among them — on the shelf of a registered
project — is the window's ticket folder, whoever owns it, and nothing
further down the list is looked at. A `ticket` argument wins over the
window's ticket. Any project may work on any ticket; only a first folder
that is no project gets no ticket of work, and the answer says in one
line to open a project instead.

A session may also send a reading of its system prompt for calibration; the
answer then echoes it and, when the key its prompt names matches, adds the
common reading kept beside that prompt (`_calibration`).

A project is chosen by its own folder only, never by a folder inside it
or by a repo folder (several projects may declare the same repo).
Deploying instructions uses the same rule (`resolve_workspace`), applied to
the first folder of the window.
"""

import functools
import re
import tempfile
import unicodedata
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import yaml

from duet.core import hints
from duet.core.config import (
    get_duet_data_path,
    get_repos_path,
    get_root_workspace_folders,
    get_user_name,
)
from duet.core.db import DatabaseManager, Entity
from duet.core.normalization import normalize_path
from duet.core.paths import is_path_inside
from duet.core.services.agent_build import (
    AgentSpec,
    build_agent_bundle,
    build_agent_environment,
    check_modules,
    collect_agent_dependencies,
    discover_agents,
    find_agent,
    parse_agent_file,
    stage_standalone_skills,
)
from duet.core.services.at_paths import AT_PREFIX
from duet.core.services.bundle_names import installed_bundles
from duet.core.services.manifest import INHERIT, MANIFEST_FILENAME, Manifest, read_manifest
from duet.core.services.navigator import planned_ticket
from duet.core.services.resolve_paths import (
    MAX_GROUPING_DEPTH,
    STATUS_DIRS,
    Resolution,
    WorkspaceRef,
    resolve_paths as _resolve_paths,
    locate_paths as _locate_paths,
)
from duet.core.services.tickets import Result as TicketResult, TicketEnv, run as _run_ticket_action
from duet.core.services.tickets.model import (
    Ticket, TicketError, TicketLookupError, TicketOwner, TicketStorageError, parse_number,
)
from duet.core.services.tickets.workspaces import WorkspaceDirectory
from duet.core.services.tickets.context_text import code
from duet.core.services.focus import (
    Context,
    _tree,
    build_context,
    context_agents,
    context_workspace_declarations,
    context_workspace_modules,
    focus_folders,
    render_context,
)
from duet.core.services.tickets.views import find_for_orientation, ticket_orientation
from duet.core.services.agent_templates import AgentDeployError, AgentInstallError
from duet.core.services.deploy_instructions import (
    AGY_AGENTS_DIR,
    CLAUDE_OUTPUT_STYLES_DIR,
    PROJECT_FOLDER_AGENT,
    _SymlinkGuard,
    _is_generated,
    _prompt_from_agent_build,
    _read_prompt_state,
    deploy_agent_environment as _deploy_agent_environment,
    deploy_instructions as _deploy_instructions,
)
from duet import locks
from duet.core.services.tabs.locks import DeployBusy, deploy_lock, deploying
from duet.core.services.tabs.store import BASKET, TabError, TabStore


TAB_INTRODUCTION = (
    "Duet wrote this section when it deployed your environment here, before the thread "
    "started. It names the folders of this workspace on this machine and the files to read first."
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

OUTSIDE_DUET = "Not a project folder: this path is outside Duet."
INSIDE_REPO = "Not a project folder: this path is inside a git-repo."
INSIDE_WORKTREE = "Not a project folder: this path is inside the worktree of a ticket."
# `Duet.wt-DUE054`: the worktree of a ticket (`services/tickets/branch_info.py`).
_TICKET_WORKTREE_RE = re.compile(r"(?P<alias>.+)\.wt-(?P<number>[A-Z]{3}(?:\d{3}|[A-Z]\d{2}))")
# A ticket folder: `<number>` or `<number>_<name>`.
_TICKET_FOLDER_RE = re.compile(r"(?P<number>[A-Z]{3}(?:\d{3}|[A-Z]\d{2}))(?:_.*)?")
OTHER_ROOTS_HEADING = (
    "**Other root projects** (this root project is meta: it manages the others):"
)
NOT_REGISTERED = (
    "Not a project folder: this folder has a manifest or is a root project "
    "folder, but no project is registered for it. Run `scan` and call "
    "`orientation` again."
)


def _not_registered() -> str:
    return hints.hint(NOT_REGISTERED, "Not a project folder: this folder has a manifest or is a root project "
                      "folder, but no project is registered for it. Run `duet project scan` and try `duet orient` again.")


# Labels of the folders an orientation answer names, in the order it names
# them and asks to read their entry points.
META_ROOT_LABEL = "meta root project folder"
ROOT_LABEL = "root project folder"
TICKETS_PROJECT_LABEL = "tickets project — the tickets this project works on live here"
TICKETS_WORKSPACE_LABEL = TICKETS_PROJECT_LABEL
OWNER_LABEL = "ticket owner project — the ticket of work lives here"
ADDITIONAL_LABEL = "additional project of the ticket"
ACTIVE_LABEL = "active project folder — this session's system prompt and skills are deployed here"
ACTIVE_ROOT_LABEL = (
    "active root project folder — this session's system prompt and skills are deployed here"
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


def _agent_key(name: str) -> str:
    """Agent names are unique up to Unicode normalization and case."""
    return unicodedata.normalize("NFC", name).casefold()


def _declared_agents(folder: Path) -> dict[str, str]:
    """The `agents` a project's manifest declares, in its order."""
    manifest = read_manifest(folder)
    return (manifest.agents if manifest else None) or {}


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

    resolve_project = resolve_workspace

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

    # === The section of a workspace ===

    def tab_section(self, number: str) -> str:
        """The section a deployed agent's prompt ends with in the workspace of ticket `number`."""
        return (f"# Workspace\n\nYou work in the Workspace `{number}`. {TAB_INTRODUCTION}\n\n"
                f"{self.tab_context(number)}\n\n## Your folder\n\n{TAB_FOLDER_RULE}\n")

    @_one_registry
    def tab_context(self, number: str) -> str:
        """What belongs to the focus ticket `number` on this machine, as Markdown.

        It depends on the ticket alone, not on an agent or a window. A bad link
        or an unknown ticket is reported in the text; unreadable shelves raise
        TicketStorageError.
        """
        return f"**User:** {code(get_user_name())}\n\n{self._focus(number)}"

    def _meta_root_entities(self, entities: list[Entity]) -> list[Entity]:
        by_drive = {e.drive_path: e for e in entities if e.parent_id is None and e.meta and e.id is not None}
        ordered: list[Entity] = []
        seen: set[int] = set()
        for folder in get_root_workspace_folders():
            ent = by_drive.get(normalize_path(Path(folder).name))
            if ent and ent.id not in seen:
                ordered.append(ent)
                seen.add(ent.id)
        for ent in sorted((e for e in by_drive.values() if e.id not in seen), key=lambda e: e.name):
            ordered.append(ent)
        return ordered

    def _meta_root_ids(self, entities: list[Entity], refs: dict[int, WorkspaceRef]) -> list[int]:
        return [e.id for e in self._meta_root_entities(entities) if e.id in refs]

    def _build_ticket_context(self, number: str) -> Context:
        return self._build_context(lambda env, directory: find_for_orientation(env, parse_number(number), directory))

    def _build_context(self, find: Callable[[TicketEnv, WorkspaceDirectory], tuple[TicketOwner, Ticket]]) -> Context:
        entities = self.db.get_workspaces()
        refs = self._refs_by_id(entities)
        env = TicketEnv(list(refs.values()), date.today(), get_repos_path(),
                        scanned_codes={e.name: e.ticket_code for e in entities})
        directory = WorkspaceDirectory(env)
        owner, ticket = find(env, directory)
        return build_context(
            owner,
            ticket,
            directory,
            refs,
            {e.id: e.parent_id for e in entities},
            meta_roots=self._meta_root_ids(entities, refs),
        )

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
                "unknown_code": "No registered project owns this ticket code.",
                "duplicate_code": "Multiple projects own this ticket code.",
                "missing": f"Ticket {code(number)} not found{location} (checked work, backlog, and archive).",
                "duplicate": "Multiple folders have this ticket number.",
            }[error.reason]
            return f"**Focus ticket:** {code('@' + number)}\n\n**Errors:**\n\n* {reason}"
        context = build_context(
            owner,
            ticket,
            directory,
            refs,
            {e.id: e.parent_id for e in entities},
            meta_roots=self._meta_root_ids(entities, refs),
        )
        return render_context(context, get_duet_data_path())

    @_one_registry
    def focus_folders(self, number: str) -> dict:
        """The folders of the focus ticket `number` for a shell: `{folders, errors}`.

        The same context the Workspace section is written from. Raises
        `TicketLookupError` for a ticket that can't be found.
        """
        context = self._build_ticket_context(number)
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
        context = build_context(
            owner,
            item,
            WorkspaceDirectory(env),
            refs,
            {e.id: e.parent_id for e in entities},
            meta_roots=self._meta_root_ids(entities, refs),
        )
        return _WindowTicket(note + ticket_orientation(env, owner, item), index=index,
                             owner=Path(owner.folder), context=context)

    def _outside_line(self, number: str, owner_folder: Path | None = None) -> _WindowTicket:
        """The one line for a ticket named outside every project."""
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
            f"{where} is no ticket of work here, because this folder is no project "
            f"folder: open a project to work on it (its owner project is "
            f"`@{owner_name}`); `{hints.show(number)}` gives its card.")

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

        A project folder's agent prompt may ship a calibration file beside it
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
        """(normalized key, body) of the calibration beside the prompt of a project folder's agent.

        Every project folder runs `GeneralPurpose`, so its calibration is the
        one beside that agent's prompt.
        """
        entity = self.resolve_workspace(path)
        folder = self._resolve_drive_path(entity) if entity else None
        if not (folder and read_manifest(folder)):
            return None
        try:
            spec = find_agent(PROJECT_FOLDER_AGENT, self._build_workspace_folders())
        except AgentDeployError:
            return None
        prompt = spec.prompt_path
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
            return _not_registered() if self._is_unregistered_workspace_folder(folder) \
                else OUTSIDE_DUET
        return self._render_workspace(entity, ticket)

    def _render_workspace(self, entity: Entity, ticket: _WindowTicket | None) -> str:
        """Answer for a project folder: paths of this machine, then entry points."""
        chain = self.db.get_entity_chain(entity.id)
        folder = self._resolve_drive_path(entity)
        if folder is None:
            return _not_registered()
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
        for meta_root in self._meta_root_entities(self.db.get_workspaces()):
            if meta_root.id != root.id:
                add(meta_root, self._resolve_drive_path(meta_root), META_ROOT_LABEL, "meta root project")
        if root.id != entity.id:
            add(root, self._resolve_drive_path(root), ROOT_LABEL, "root project")
        code_line = self._ticket_code_line(entity, manifest, add)
        if root.id == entity.id:
            add(entity, folder, ACTIVE_ROOT_LABEL, "root project")
        else:
            add(entity, folder, ACTIVE_LABEL, "project")
        if ticket and ticket.owner is not None:
            owner = self.resolve_workspace(str(ticket.owner))
            if owner and all(item.entity.id != owner.id for item in listed):
                add(owner, ticket.owner, OWNER_LABEL, "ticket owner project")
        context = ticket.context if ticket else None
        for node in context.additional if context else []:
            extra = self.resolve_workspace(str(node.folder))
            if extra:
                add(extra, node.folder, ADDITIONAL_LABEL, "additional project")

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
        """The `**Ticket code:**` line; for a desk, also lists its tickets project."""
        if manifest is None or manifest.ticket_code is None:
            return ""
        if manifest.own_ticket_code:
            return f"**Ticket code:** `{manifest.own_ticket_code}`"
        home, code = self._tickets_workspace(entity)
        if home is not None:
            add(home, self._resolve_drive_path(home), TICKETS_PROJECT_LABEL, "tickets project")
            return (f"**Ticket code:** `{code}`, inherited from `@{home.name}`: this project "
                    f"works on its tickets")
        return ("**Ticket code:** Error: this project has `ticket-code: inherit`, but no "
                "project above it has a ticket code of its own, so it has no tickets. "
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
                declared.append(_path_line(workspace.name, "project folder", workspace_folder))
            elif alias in (manifest.reference_repos or {}):
                declared.append(
                    _path_line(workspace.name, "project folder, read-only reference",
                               workspace_folder)
                )
        if not declared:
            declared = ["no project declares this repo"]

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
        return TabStore(get_duet_data_path() / "workspaces" / "bb")

    @property
    def agents_root(self) -> Path:
        return get_duet_data_path() / "agents"

    @_one_registry
    def list_agents(self, ticket: str | None = None, project: str | None = None) -> list[dict]:
        """Discover all agents across registered projects; mark which the form offers and in what order.

        An agent is `visible` only where a project's `agents` declares it (see
        `context_agents`); `rank` is its place on the form and `offered_by` the
        project that declares it there, both None when hidden.
        With `project`, the form is that of a ticket created from this project
        now. Without either, every agent some project declares is visible. Hidden
        agents stay listed: they can still be started by name.

        Raises:
            UnknownProject, TicketError: no ticket can be created from `project`.
        """
        entities = self.db.get_workspaces()
        refs = self._refs_by_id(entities)
        project_folders = {ref.name: str(ref.folder) for ref in refs.values()}
        specs = discover_agents(project_folders, strict=False)

        if project is not None:
            order = context_agents(self._build_context(lambda env, _: planned_ticket(env, project)))
        elif ticket is None:
            order = [(name, ref.name) for ref in refs.values() for name in _declared_agents(ref.folder)]
        else:
            try:
                order = context_agents(self._build_ticket_context(ticket))
            except (TicketError, TicketLookupError):
                # The ticket can't be read: offer what the meta projects give everywhere.
                order = [(name, refs[e.id].name) for e in self._meta_root_entities(entities) if e.id in refs
                         for name, scope in _declared_agents(refs[e.id].folder).items()
                         if scope == "subtree"]
        ranks: dict[str, tuple[int, str]] = {}
        for name, project in order:
            ranks.setdefault(_agent_key(name), (len(ranks), project))

        base = self.agents_root
        rows = []
        for spec in sorted(specs.values(), key=lambda s: s.name.casefold()):
            rank, offered_by = (ranks.get(_agent_key(spec.name), (None, None))
                                if spec.visible and not spec.retired else (None, None))
            rows.append({
                "name": spec.name,
                "icon": spec.icon,
                "description": spec.description,
                "owner_project": spec.owner_project,
                "bundle": spec.bundle,
                "path": str(base / spec.name),
                "source": spec.prompt_ref,
                "keep_coding_instructions": spec.keep_coding_instructions,
                "retired": spec.retired,
                "visible": rank is not None,
                "rank": rank,
                "offered_by": offered_by,
            })
        return rows

    def deploy_instructions(self, target: str, ticket: str | None = None) -> dict:
        """Deploy a project folder's `context.json`, an instruction bundle, or an agent."""
        try:
            with locks.deployment.hold():
                return self._deploy(target, ticket)
        except locks.Busy as error:
            raise AgentInstallError(target, str(error)) from error

    def _deploy(self, target: str, ticket: str | None) -> dict:
        kind, payload = self._classify_deploy_target(target, ticket=ticket)
        if kind == "unknown":
            return {"status": "unknown", "reason": payload}
        # One installation-wide preflight, including projects without open tabs.
        with self.db.snapshot():
            installed_bundles(
                self._build_workspace_folders(), get_repos_path(),
                target=f"@{payload[0].name}/instructions/{payload[1]}" if kind == "bundle" else None,
            )
        if kind == "project":
            folder, manifest = payload
            if ticket is not None:
                raise AgentDeployError(f"@{manifest.name}", "only an agent can be deployed into a workspace tab")
            # The project's `skills`, `modules` and `mcp_servers` reach the agents of every
            # workspace tab whose tree holds it: build them all before the folder is written.
            pairs = self._preflight_project_tabs(manifest.name)
            try:
                with deploy_lock(str(folder)):
                    report = self._deploy_project_folder(folder)
            except DeployBusy as error:
                raise AgentInstallError(f"@{manifest.name}", str(error)) from error
            tab_failures = self._deploy_tab_pairs(pairs)
            if tab_failures:
                raise AgentInstallError(
                    f"@{manifest.name}",
                    "; ".join(f"{t}: {getattr(err, 'reason', err)}" for t, err in tab_failures),
                )
            return {"status": "ok", **report}
        if kind == "bundle":
            ref, bundle_name, _ = payload
            bundle_ref = f"@{ref.name}/instructions/{bundle_name}"
            if ticket is not None:
                raise AgentDeployError(bundle_ref, "a bundle cannot be deployed into a single workspace tab; pass an agent name")
            return self._deploy_bundle(bundle_ref)
        return self._deploy_agent_spec(payload, ticket)

    @_one_registry
    def _classify_deploy_target(self, raw_target: str, *, ticket: str | None = None) -> tuple[str, object]:
        raw = raw_target.strip()
        if not raw:
            return "unknown", "not_a_project_folder"
        project_folders = self._build_workspace_folders()

        # Bare agent name (e.g. `Genesis` or `News`).
        if not raw.startswith(AT_PREFIX) and not Path(raw).is_absolute() and "/" not in raw and "\\" not in raw:
            return "agent", find_agent(raw, project_folders)

        resolved: Path | None = None
        if raw.startswith(AT_PREFIX):
            if ticket is not None and "/" not in raw:
                try:
                    return "agent", find_agent(raw[1:], project_folders)
                except AgentDeployError:
                    pass
            res = self.resolve_paths([raw])[0]
            if res.absolute is not None:
                resolved = res.absolute.resolve()
            elif "/" not in raw:
                try:
                    return "agent", find_agent(raw[1:], project_folders)
                except AgentDeployError:
                    return "unknown", "not_a_project_folder"
        elif Path(raw).is_absolute():
            resolved = Path(normalize_path(raw)).resolve()

        if resolved is None:
            return "unknown", "not_a_project_folder"

        entity = self.resolve_workspace(str(resolved))
        if entity and entity.id:
            folder = self._resolve_drive_path(entity)
            manifest = self._deploy_manifest(folder) if folder else None
            if not (folder and manifest):
                return "unknown", "no_project_manifest"
            return "project", (folder, manifest)

        refs = sorted(self._workspace_refs(), key=lambda r: len(r.folder.resolve().parts), reverse=True)
        for ref in refs:
            root = ref.folder.resolve()
            if not is_path_inside(resolved, root):
                continue
            rel = resolved.relative_to(root).parts
            if (
                len(rel) == 2
                and rel[0] == "instructions"
                and resolved.is_dir()
                and not resolved.is_symlink()
            ):
                return "bundle", (ref, normalize_path(rel[1]), resolved)
            if (
                len(rel) == 4
                and rel[0] == "instructions"
                and rel[2] == "agents"
                and rel[3].endswith(".md")
                and resolved.is_file()
            ):
                if rel[3].endswith("-calibration.md"):
                    stem = rel[3][: -len("-calibration.md")]
                    return "agent", find_agent(stem, project_folders)
                parsed = parse_agent_file(
                    resolved,
                    normalize_path(ref.name),
                    ref.folder,
                    normalize_path(rel[1]),
                    ref.folder / "instructions" / rel[1],
                )
                return "agent", find_agent(parsed.name, project_folders)
            break

        return "unknown", "not_a_project_folder"

    def _deploy_agent_spec(self, spec: AgentSpec, ticket: str | None) -> dict:
        store = self.tab_store
        base_target = self._base_agent_folder(spec.name)
        ref = spec.prompt_ref
        try:
            if ticket is not None:
                tab_target = self._agent_folder(store, ticket, spec.name)
                with deploy_lock(ticket, spec.name):
                    if not base_target.is_dir():
                        with deploy_lock(str(base_target)):
                            if not base_target.is_dir():
                                self._deploy_agent_to(spec.name, base_target, None)
                    report = self._deploy_agent_to(spec.name, tab_target, ticket)
                return {"status": "ok", **report, "path": str(tab_target), "base_path": str(base_target)}

            # A tab adds its projects' modules, which may clash with the agent's own:
            # check every tab's build before the base folder is written.
            self._preflight_agent_tabs(spec)
            report, failed, count = None, [], 1
            try:
                with deploy_lock(str(base_target)):
                    report = self._deploy_agent_to(spec.name, base_target, None)
            except (AgentInstallError, DeployBusy) as error:
                failed.append((base_target, error))

            busy = {number: deploying(number, spec.name) for number in store.numbers()}
            tabs = [n for n in busy if busy[n] or store.agent_folder(n, spec.name)]
            if tabs:
                with ThreadPoolExecutor(MAX_PARALLEL_DEPLOYS, thread_name_prefix="deploy") as pool:
                    results = list(pool.map(lambda n: self._deploy_to_tab(store, n, spec.name), tabs))
                deployed = [error for error in results if error is not SKIPPED]
                count += len(deployed)
                failed += [
                    (store.folder(number) / spec.name, error)
                    for number, error in zip(tabs, results)
                    if isinstance(error, Exception)
                ]
        except (DeployBusy, TabError) as error:
            raise AgentInstallError(ref, str(error)) from error
        if failed:
            if count == 1 and isinstance(failed[0][1], AgentDeployError):
                raise failed[0][1]
            raise AgentInstallError(
                ref,
                "; ".join(f"{target}: {getattr(error, 'reason', error)}" for target, error in failed),
            )
        return {"status": "ok", **report, "path": str(base_target)}

    def _bar_tabs(self) -> list[str]:
        """The workspace tabs on the bar. A tab in the Basket is updated when it comes back."""
        store = self.tab_store
        numbers = []
        for number in store.numbers():
            try:
                if store.layout().place(number) != BASKET:
                    numbers.append(number)
            except TabError:
                continue
        return numbers

    def _hosted_agents(self, number: str, specs: dict[str, AgentSpec]) -> list[AgentSpec]:
        """The agents that have, or are getting, an environment in the tab of `number`."""
        store = self.tab_store
        return [
            spec for spec in sorted(specs.values(), key=lambda s: s.name.casefold())
            if deploying(number, spec.name) or store.agent_folder(number, spec.name)
        ]

    def _tab_projects(self, number: str) -> tuple[Context | None, set[str]]:
        """The context of the tab's focus ticket and the names of the projects in its tree."""
        try:
            context = self._build_ticket_context(number)
        except TicketError:
            return None, set()
        return context, {node.name for node in _tree(context.roots)[1]}

    def _tab_inputs(self, number: str, ref: str) -> dict:
        """What the tab of `number` adds to an agent: its section and what its projects give.

        A bad link or an unknown ticket leaves the projects out (the section
        reports it); unreadable shelves stop the deploy into the tab.
        """
        try:
            section = self.tab_section(number)
            try:
                context = self._build_ticket_context(number)
            except (TicketError, TicketLookupError):
                context = None
        except TicketStorageError as exc:
            raise AgentInstallError(ref, f"could not read the ticket shelves for {number}") from exc
        skills, mcp_servers = context_workspace_declarations(context) if context else ([], {})
        return {
            "section": section,
            "workspace_skills": skills,
            "workspace_mcp_servers": mcp_servers,
            "workspace_modules": context_workspace_modules(context) if context else [],
        }

    def _preflight_tab(
        self,
        number: str,
        spec: AgentSpec,
        repos_path: Path | None,
        project_folders: dict[str, str],
    ) -> None:
        """Build `spec` for the tab of `number` as its deploy would. Writes nothing.

        Raises what the deploy into the tab would raise before its first
        write: a broken build, a module name from two sources (the agent's own
        and one its projects give), an unreadable state.
        """
        target = self._agent_folder(self.tab_store, number, spec.name)
        _read_prompt_state(target, _SymlinkGuard(target, [], strict=True))
        inputs = self._tab_inputs(number, spec.prompt_ref)
        modules, skills = inputs["workspace_modules"], inputs["workspace_skills"]
        build = build_agent_environment(spec, repos_path, project_folders, workspace_modules=modules)
        _prompt_from_agent_build(build, inputs["section"])
        with tempfile.TemporaryDirectory(prefix="duet-tab-") as tmp:
            stage_standalone_skills(skills, Path(tmp), repos_path, project_folders, strict=False, warnings=[])

    @_one_registry
    def _preflight_agent_tabs(self, spec: AgentSpec) -> None:
        """Build `spec` for every bar tab it lives in. Writes nothing.

        Only what the build itself refuses stops the deploy; unreadable
        shelves and install troubles stay with their own tab, as in the deploy.
        """
        project_folders = self._build_workspace_folders()
        repos_path = get_repos_path()
        for number in self._bar_tabs():
            if not self._hosted_agents(number, {spec.name: spec}):
                continue
            try:
                inputs = self._tab_inputs(number, spec.prompt_ref)
            except AgentInstallError:
                continue
            build = build_agent_environment(
                spec, repos_path, project_folders, workspace_modules=inputs["workspace_modules"]
            )
            _prompt_from_agent_build(build, inputs["section"])

    @_one_registry
    def _preflight_project_tabs(self, project: str) -> list[tuple[str, str]]:
        """Check every agent in the bar tabs whose tree holds `project`; return those (tab, agent) pairs."""
        project_folders = self._build_workspace_folders()
        repos_path = get_repos_path()
        specs = discover_agents(project_folders, strict=False)
        pairs: list[tuple[str, str]] = []
        for number in self._bar_tabs():
            hosted = self._hosted_agents(number, specs)
            if not hosted or project not in self._tab_projects(number)[1]:
                continue
            for spec in hosted:
                self._preflight_tab(number, spec, repos_path, project_folders)
                pairs.append((number, spec.name))
        return pairs

    def _deploy_tab_pairs(self, pairs: list[tuple[str, str]]) -> list[tuple[Path, Exception]]:
        """Deploy each (tab, agent) pair, a few at once; return the failures."""
        if not pairs:
            return []
        store = self.tab_store
        with ThreadPoolExecutor(MAX_PARALLEL_DEPLOYS, thread_name_prefix="deploy-tab") as pool:
            results = list(pool.map(lambda p: self._deploy_to_tab(store, p[0], p[1]), pairs))
        return [
            (store.folder(number) / agent_name, error)
            for (number, agent_name), error in zip(pairs, results)
            if isinstance(error, Exception)
        ]

    def _preflight_project_agent(self, repos_path: Path | None, project_folders: dict[str, str]) -> None:
        """Build the agent of every project folder in staging. Writes nothing."""
        spec = find_agent(PROJECT_FOLDER_AGENT, project_folders)
        if not spec.keep_coding_instructions:
            raise AgentDeployError(
                spec.prompt_ref,
                f"{PROJECT_FOLDER_AGENT} is installed into project folders over the client's own coding "
                "instructions and needs keep_coding_instructions: true",
            )
        with tempfile.TemporaryDirectory(prefix="duet-project-agent-") as tmp:
            build = build_agent_bundle(spec, repos_path, project_folders, Path(tmp))
            _prompt_from_agent_build(build, None)

    def _deploy_bundle(self, bundle_ref: str) -> dict:
        """Rebuild everything that uses `bundle_ref`, after checking all of it in staging.

        What uses a bundle: the agents built from it or from its parts and
        modules (their base folders and every tab they live in); the agents of
        the bar tabs whose projects give them a module or a skill from it; and
        the project folders Duet has already deployed into whose own `skills`
        come from it. A project folder gets `GeneralPurpose` only from a deploy
        of the folder itself, so a folder Duet has never deployed into stays
        untouched, and one that only runs `GeneralPurpose` catches up on its
        next deploy.
        """
        with self.db.snapshot():
            project_folders = self._build_workspace_folders()
            repos_path = get_repos_path()
            specs = discover_agents(project_folders, strict=True)
            prefix = bundle_ref + "/"

            def uses_bundle(deps: set[str]) -> bool:
                return bundle_ref in deps or any(dep.startswith(prefix) for dep in deps)

            # Phase 1 (atomic pre-flight): trace transitive partial + module dependencies,
            # compile every affected agent and check every bundle module, and validate every
            # manifest and target state BEFORE touching any file on disk.
            affected_agents: list[AgentSpec] = []
            for spec in sorted(specs.values(), key=lambda s: s.name.casefold()):
                static_deps = collect_agent_dependencies(spec, repos_path, project_folders)
                depends_on_bundle = spec.bundle_ref == bundle_ref or uses_bundle(static_deps)
                try:
                    build = build_agent_environment(spec, repos_path, project_folders)
                except AgentDeployError:
                    if depends_on_bundle:
                        raise
                    continue
                if depends_on_bundle or uses_bundle(build.dependencies):
                    _prompt_from_agent_build(build, None)
                    base_target = self._base_agent_folder(spec.name)
                    _read_prompt_state(base_target, _SymlinkGuard(base_target, [], strict=True))
                    affected_agents.append(spec)

            # Every module of the bundle must pass, used or not yet, as the agent module it is.
            bundle_res = self.resolve_paths([bundle_ref])[0]
            if bundle_res.absolute and (bundle_res.absolute / "modules").is_dir():
                mod_refs = [
                    f"{bundle_ref}/modules/{entry.name}"
                    for entry in sorted((bundle_res.absolute / "modules").iterdir(), key=lambda p: p.name)
                    if not entry.name.startswith(".") and entry.is_dir() and not entry.is_symlink()
                ]
                check_modules(mod_refs, repos_path, project_folders)

            # Projects whose own `skills` use the bundle. Their tabs are refreshed below either
            # way; their folders only if Duet has deployed into them before.
            affected_projects: list[Path] = []
            skill_affected_projects: set[str] = set()
            for ref in self._workspace_refs():
                manifest = read_manifest(ref.folder)
                if not (manifest and manifest.skills):
                    continue
                direct = any(s == bundle_ref or s.startswith(prefix) for s in manifest.skills)
                with tempfile.TemporaryDirectory(prefix="duet-proj-skills-") as tmp:
                    _, skill_deps = stage_standalone_skills(
                        manifest.skills, Path(tmp), repos_path, project_folders, strict=False, warnings=[]
                    )
                if not (direct or uses_bundle(skill_deps)):
                    continue
                skill_affected_projects.add(ref.name)
                if not _has_duet_deploy(ref.folder):
                    continue
                _read_prompt_state(ref.folder, _SymlinkGuard(ref.folder, []))
                if not affected_projects:
                    self._preflight_project_agent(repos_path, project_folders)
                affected_projects.append(ref.folder)

            # Bar tabs: every agent rebuilt there gets its tab's section, skills and modules,
            # so each one is built here as it will be installed. An agent not rebuilt above is
            # still affected when its tab's projects give it a skill or a module from the bundle.
            affected_names = {s.name.casefold() for s in affected_agents}
            tab_pairs: list[tuple[str, str]] = []
            for number in self._bar_tabs():
                hosted = self._hosted_agents(number, specs)
                if not hosted:
                    continue
                context, tab_projects = self._tab_projects(number)
                modules = context_workspace_modules(context) if context else []
                skills_used = bool(tab_projects & skill_affected_projects)
                for spec in hosted:
                    rebuilt = spec.name.casefold() in affected_names
                    if not (rebuilt or skills_used or (modules and uses_bundle(
                        collect_agent_dependencies(spec, repos_path, project_folders, workspace_modules=modules)
                    ))):
                        continue
                    self._preflight_tab(number, spec, repos_path, project_folders)
                    if not rebuilt:
                        tab_pairs.append((number, spec.name))

        agents_deployed: list[str] = []
        projects_deployed: list[str] = []
        warnings: list[str] = []
        errors: list[str] = []
        for spec in sorted(affected_agents, key=lambda s: s.name.casefold()):
            res = self._deploy_agent_spec(spec, None)
            agents_deployed.append(spec.name)
            warnings.extend(res.get("warnings", []))
            errors.extend(res.get("errors", []))
        for folder in sorted(affected_projects):
            with deploy_lock(str(folder)):
                res = self._deploy_project_folder(folder)
            projects_deployed.append(str(folder))
            warnings.extend(res.get("warnings", []))
            errors.extend(res.get("errors", []))

        tab_failures = self._deploy_tab_pairs(tab_pairs)
        if tab_failures:
            raise AgentInstallError(
                bundle_ref,
                "; ".join(f"{t}: {getattr(err, 'reason', err)}" for t, err in tab_failures),
            )

        return {
            "status": "ok",
            "mode": "bundle",
            "bundle": bundle_ref,
            "notes": [],
            "deployed": {
                "agents_deployed": agents_deployed,
                "projects_deployed": projects_deployed,
            },
            "warnings": warnings,
            "errors": errors,
        }

    def _deploy_to_tab(self, store: TabStore, number: str, agent: str) -> object:
        """Deploy an agent into a tab if it is used there and the tab is on the bar."""
        try:
            with deploy_lock(number, agent):
                target = store.agent_folder(number, agent)
                if not target or store.layout().place(number) == BASKET:
                    return SKIPPED
                self._deploy_agent_to(agent, target, number)
        except (AgentDeployError, DeployBusy, TabError) as error:
            return error
        return None

    def _base_agent_folder(self, agent: str) -> Path:
        if not re.fullmatch(r"\w[\w.-]*", agent):
            raise AgentDeployError(f"agent:{agent}", "the agent's name can't be used as a folder name")
        root = self.agents_root
        target = root / agent
        for path in (root, target):
            if path.is_symlink():
                raise AgentDeployError(f"agent:{agent}", f"{path} is a symlink")
        return target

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
            raise AgentDeployError(f"agent:{agent}", f"{ticket} has no tab on this machine")
        if not re.fullmatch(r"\w[\w.-]*", agent):
            raise AgentDeployError(f"agent:{agent}", "the agent's name can't be used as a folder name")
        target = store.folder(ticket) / agent
        for path in (target.parent.parent, target.parent, target):
            if path.is_symlink():
                raise AgentDeployError(f"agent:{agent}", f"{path} is a symlink")
        return target

    @_one_registry
    def _deploy_project_folder(self, folder: Path) -> dict:
        """Build from the project's `context.json` as it is now and install into `folder`. Call under its lock."""
        manifest = self._deploy_manifest(folder)
        if not manifest:
            raise AgentDeployError(str(folder), "the project has no readable manifest")
        return _deploy_instructions(folder, manifest, get_repos_path(), self._build_workspace_folders())

    @_one_registry
    def _deploy_agent_to(self, agent_name: str, target: Path, ticket: str | None) -> dict:
        """Compile `agent_name` from its bundle and install into `target` (base folder or workspace tab).

        In a tab the agent also gets what the projects of the tab's tree give
        the agents of its workspace: `skills`, `mcp_servers` and `modules`.
        """
        project_folders = self._build_workspace_folders()
        spec = find_agent(agent_name, project_folders)
        inputs = self._tab_inputs(ticket, spec.prompt_ref) if ticket is not None else {}
        return _deploy_agent_environment(
            spec,
            target,
            get_repos_path(),
            project_folders,
            **inputs,
        )


# A deploy into every tab: how many at once, and the mark of a tab that didn't need it.
MAX_PARALLEL_DEPLOYS = 4
SKIPPED = object()

# The same frontmatter shape the deployer reads from a system prompt.
_FRONTMATTER_RE = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL)


def _has_duet_deploy(folder: Path) -> bool:
    """Whether the project folder already runs `GeneralPurpose`: Duet generated its prompt for some client.

    Only a deploy of the folder itself installs it. A bundle deploy refreshes
    the folders that pass this check and nothing else, so it never adds the
    agent to a folder, not even one holding skills or an older agent from
    earlier deploys: those catch up on their next deploy.
    """
    # Codex reads an additive agent from a project doc, and only GeneralPurpose is additive there.
    patterns = (
        f"{CLAUDE_OUTPUT_STYLES_DIR}/{PROJECT_FOLDER_AGENT}.md",
        f"{AGY_AGENTS_DIR}/{PROJECT_FOLDER_AGENT}/agent.md",
        ".duet-instructions*.md",
    )
    return any(
        not path.is_symlink() and _is_generated(path)
        for pattern in patterns
        for path in folder.glob(pattern)
    )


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
