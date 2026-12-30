"""Hierarchy scanner for Duet entities.

Backend is a strict reader: walks each root workspace folder and registers
the workspaces in it — folders with a valid `context.json` (v4) whose
`INDEX.md` frontmatter gives a `name` (`services/manifest.py`). Host owns all
auto-upgrade and self-heal of legacy manifests.

Key behaviors:
- Single recursive function `_scan_workspace` for every level.
- Global name uniqueness: priority-based (workspace > product_repo > reference_repo).
- A repo declared by several workspaces under one name with one address is one
  shared clone: registered once, no collision. One name with different
  addresses is a `repo_collision`.
- `git_repos` registers N `product_repo` children (one per alias); Drive
  recursion still continues so nested workspace folders are discoverable.
- Deterministic order: readdir results sorted by name.
- Ticket codes: a code declared by two or more workspaces is reported as
  `ticket_code_collision`; `inherit` is not a code and never collides. The
  scanner only reports; `resolve_paths` refuses such a code at call time.
- The frontmatter of every registered workspace's `INDEX.md` is kept in
  `index_frontmatters`, so the watcher can tell a change of fields from an
  edit of the body.
- The walk builds the registry in an in-memory staging database and swaps it
  into the target with `DatabaseManager.replace_all` only when it completes:
  readers never see a half-built registry, and a failed walk leaves the
  previous one in place. Scans are serialized by `EntitiesService.run_scan`.
- Ticket shelves are not searched: `work/`, `backlog/` and `archive/` directly
  inside any workspace, whatever its `ticket-code`, so a `context.json` there
  (a review's snapshot of a manifest, say) registers and reports nothing, and
  assigning a code hides no workspace. Inside a plain folder, one without a
  `context.json`, folders of those names are searched as any other.
- An inaccessible subtree or an unusable root prevents publication. A
  malformed nested declaration is still reported without hiding its children.
"""

import os
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Callable

from duet.core import access
from duet.core.db import DatabaseManager, Entity
from duet.core.config import get_duet_config_path, get_root_workspace_folders, get_repos_path
from duet.core.normalization import normalize_path
from duet.core.paths import is_path_inside
from duet.core.description import frontmatter_block
from duet.core.services.manifest import INDEX_FILENAME, MANIFEST_FILENAME, Manifest, read_manifest
from duet.core.services.tickets.model import SHELVES


def make_scan_result(
    status: str,
    entities_count: int = 0,
    errors: list[dict] | None = None,
    **extra,
) -> dict:
    """Build a scan result dict conforming to the ScanResult contract.

    All scan code paths MUST use this to guarantee required fields are present.
    """
    result = {
        "status": status,
        "entities_count": entities_count,
        "errors": errors if errors is not None else [],
    }
    result.update(extra)
    return result


# Type priorities: lower number = higher priority.
# All workspace entities share priority 2; product_repo and reference_repo
# stay at their original priorities. Collisions across workspaces produce
# suffix `(1)` for the second-comer.
TYPE_PRIORITIES = {
    "workspace": 2,
    "product_repo": 3,
    "reference_repo": 5,
}


def _same_address(a: str | None, b: str | None) -> bool:
    """Compare two repo addresses, ignoring a trailing `/` and `.git`."""
    def norm(url: str | None) -> str:
        return (url or "").strip().rstrip("/").removesuffix(".git")
    return bool(norm(a)) and norm(a) == norm(b)


class IncompleteWalkError(Exception):
    """A folder that may hold workspaces couldn't be searched."""

    def __init__(self, folder: Path, reason: str):
        super().__init__(f"`{folder}`: {reason}")
        self.folder = folder
        self.reason = reason


def _has_manifest(folder: Path) -> bool:
    """Whether the folder has a `context.json`, asked the way the reader opens it.

    Comparing names from a listing would answer differently for `Context.json`
    on a drive that ignores case. A manifest that can't be reached is there:
    reading it then says what is wrong.
    """
    try:
        os.stat(folder / MANIFEST_FILENAME)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return True


def _is_shelf(folder: Path) -> bool:
    """Whether a workspace's subfolder is the one its tickets go to. A drive that ignores case has `Work` for it."""
    name = folder.name
    if name in SHELVES:
        return True
    try:
        return name.lower() in SHELVES and os.path.samefile(folder, folder.with_name(name.lower()))
    except OSError:
        return False


def _is_searched(folder: Path, in_workspace: bool) -> bool:
    """Whether the scan enters a subfolder: not a hidden one, and not a workspace's shelf."""
    return not folder.name.startswith(".") and not (in_workspace and _is_shelf(folder))


def _subfolders(entries: Iterable[os.DirEntry], in_workspace: bool) -> Iterator[Path]:
    for entry in entries:
        if _is_searched(path := Path(entry.path), in_workspace) and entry.is_dir():
            yield path


def find_workspace_folders() -> list[Path]:
    """Every folder with a `context.json` under the root workspace folders.

    Walks what the scan walks, but never passes over what it can't read: the
    caller concludes from the list that something does *not* exist.

    Raises:
        IncompleteWalkError: a root is unavailable or isn't a workspace, or a
            folder can't be listed.
        ConfigError: the roots can't be read from the settings.
    """
    found: list[Path] = []

    def walk(folder: Path, is_root: bool = False) -> None:
        try:
            with os.scandir(folder) as listing:
                entries = sorted(listing, key=lambda entry: entry.name)
            in_workspace = _has_manifest(folder)
            children = list(_subfolders(entries, in_workspace))
        except OSError as error:
            raise IncompleteWalkError(folder, error.strerror or str(error)) from error
        if is_root and not in_workspace:
            # An unmounted or unsynced drive can leave an empty folder in its place.
            raise IncompleteWalkError(folder, f"this root folder has no {MANIFEST_FILENAME}")
        if in_workspace:
            found.append(folder)
        for child in children:
            walk(child)

    for root in get_root_workspace_folders():
        walk(Path(root), is_root=True)
    return found


def workspace_chain(folder: Path) -> list[Path]:
    """A workspace folder and the folders with a `context.json` above it, up to its root.

    Nearest first, as they are on disk now: the registry may be older. Whether
    a manifest can be read is for the caller to check.

    Raises:
        IncompleteWalkError: the scan wouldn't get to this folder.
        ConfigError: the roots can't be read from the settings.
    """
    root = next((Path(r) for r in get_root_workspace_folders() if is_path_inside(folder, r)), None)
    if root is None:
        raise IncompleteWalkError(folder, "it is in none of the root project folders")
    chain = [root] if _has_manifest(root) else []
    if not chain:
        raise IncompleteWalkError(root, f"this root folder has no {MANIFEST_FILENAME}")
    current, in_workspace = root, True
    for name in folder.relative_to(root).parts:
        if not _is_searched(current / name, in_workspace):
            raise IncompleteWalkError(current / name, "folders here are not searched for workspaces")
        current, in_workspace = current / name, _has_manifest(current / name)
        if in_workspace:
            chain.insert(0, current)
    if not in_workspace:
        raise IncompleteWalkError(folder, f"it has no {MANIFEST_FILENAME}")
    return chain


class Scanner:
    """Scans configured root workspace folders and rebuilds entities.db."""

    def __init__(
        self,
        db: DatabaseManager,
        on_error: Callable[[str], None] | None = None,
        repos_path: Path | None = None,
    ):
        # The registry the scan replaces; during a scan `self.db` is the staging one.
        self.target_db = db
        self.db = db
        self.on_error = on_error
        self.repos_path = repos_path or get_repos_path()
        self._scan_in_progress = False
        # Current root workspace folder being scanned (for relative path calculation)
        self._current_root_folder: Path | None = None
        # Structured errors collected during scan
        self.errors: list[dict] = []
        self._unavailable: dict[Path, str] = {}
        # ticket code → [(workspace name, manifest path)] seen during the walk
        self._ticket_codes: dict[str, list[tuple[str, Path]]] = {}
        # INDEX.md path → its raw frontmatter, for every registered workspace
        self.index_frontmatters: dict[str, str] = {}

    def _to_relative_path(self, absolute_path: Path) -> str:
        """Convert absolute path to relative path from current root workspace's parent.

        Path format: {root_folder_name}/{relative_path}
        - For root (the root workspace folder itself): returns just the folder name
        - For nested: {root_folder_name}/Stream/Product
        - Normalizes slashes to forward slashes
        - Normalizes Unicode to NFC (macOS filesystem uses NFD)

        This ensures uniqueness across multiple root workspace folders.
        """
        if self._current_root_folder is None:
            return normalize_path(str(absolute_path))

        root_name = self._current_root_folder.name

        try:
            relative = absolute_path.relative_to(self._current_root_folder)
            relative_str = str(relative).replace("\\", "/")
            if relative_str == ".":
                result = root_name
            else:
                result = f"{root_name}/{relative_str}"
            return normalize_path(result)
        except ValueError:
            return normalize_path(str(absolute_path))

    def scan(self) -> dict:
        """Run full scan of root workspace folders.

        Returns scan statistics and errors.
        """
        if self._scan_in_progress:
            return make_scan_result("skipped", reason="scan already in progress")

        try:
            self._scan_in_progress = True
            self.errors = []
            self._ticket_codes = {}
            self.index_frontmatters = {}
            self.db = DatabaseManager(Path(":memory:"))
            self.db.init()

            self._unavailable.clear()
            try:
                roots = [Path(name) for name in get_root_workspace_folders()]
            except OSError as error:
                self._unavailable[get_duet_config_path()] = f"Cannot determine the project roots: {error}"
                roots = []
            for root in roots:
                if not root.is_absolute():
                    self._unavailable[root] = "expected an absolute path"
                    continue
                self._current_root_folder = root
                self._visit(root, parent_id=None)

            # A drive can disappear after we visited it but before publication.
            for root in roots:
                if root not in self._unavailable:
                    access.check_folder(root, project=True, problems=self._unavailable)
            access.refuse(self._unavailable, scanning=True)

            self._report_ticket_code_collisions()
            entities = self.db.get_all_entities()
            self.target_db.init()
            if not roots and self.target_db.get_workspaces():
                raise access.AccessError("No project roots are configured. Duet kept the existing registry. "
                                         "Check root_workspace_folders in settings.json before scanning.")
            self.target_db.replace_all(entities)
            return make_scan_result("completed", entities_count=len(entities), errors=self.errors)
        finally:
            if self.db is not self.target_db:
                self.db.close()
                self.db = self.target_db
            self._scan_in_progress = False

    def _find_available_name(self, base_name: str) -> str:
        """Find first available name with suffix (1), (2), etc."""
        counter = 1
        name = f"{base_name} ({counter})"
        while self.db.name_exists(name):
            counter += 1
            name = f"{base_name} ({counter})"
        return name

    def _resolve_unique_name(
        self, base_name: str, new_type: str, manifest_path: Path | None = None
    ) -> str:
        """Resolve name for a new entity using priority-based algorithm.

        If name exists:
        - Compare priorities (lower = higher priority)
        - If new entity has higher priority → rename existing, return original name
        - If new entity has lower/equal priority → return suffixed name
        """
        existing = self.db.find_by_name(base_name)

        if not existing:
            return base_name

        new_priority = TYPE_PRIORITIES.get(new_type, 99)
        existing_priority = TYPE_PRIORITIES.get(existing.type, 99)

        repo_types = {"product_repo", "reference_repo"}
        if new_type in repo_types or existing.type in repo_types:
            reason_code = "repo_collision"
        else:
            reason_code = "name_collision"

        path_str = str(manifest_path) if manifest_path else base_name

        if new_priority < existing_priority:
            suffixed_name = self._find_available_name(base_name)
            self.db.update_entity_name(existing.id, suffixed_name)
            self.errors.append({
                "path": path_str,
                "reason_code": reason_code,
                "description": (
                    f'Name collision: "{base_name}" — {new_type} claims name, '
                    f'{existing.type} renamed to "{suffixed_name}"'
                ),
            })
            return base_name
        else:
            suffixed_name = self._find_available_name(base_name)
            self.errors.append({
                "path": path_str,
                "reason_code": reason_code,
                "description": (
                    f'Name collision: "{base_name}" — {new_type} renamed to "{suffixed_name}"'
                ),
            })
            return suffixed_name

    def _is_shared_repo(self, repo_entity_name: str, url: str) -> bool:
        """True when this repo is already registered under the same name and address.

        The identity of a clone on disk is its name: `X` means `repos/X.git`.
        Several workspaces may declare the same name with the same address —
        that is one shared clone, registered once (by the first declarer) and
        not a collision. The same name with a different address is a real
        conflict over one clone folder and goes on to `repo_collision`.
        """
        existing = self.db.find_by_name(repo_entity_name)
        if existing is None or existing.type not in ("product_repo", "reference_repo"):
            return False
        return _same_address(existing.git_url, url)

    def _visit(self, folder: Path, parent_id: int | None) -> None:
        """Keep checking siblings so a single refusal can name every blocked folder."""
        try:
            self._scan_workspace(folder, parent_id)
        except OSError as error:
            self._unavailable[folder] = access.describe(folder, error)

    def _scan_workspace(self, folder_path: Path, parent_id: int | None) -> None:
        """Scan a folder as a workspace.

        Reads `context.json` and the frontmatter of `INDEX.md`. Folders
        without a usable manifest are traversed (recurse into children to
        find deeper workspaces); a folder with `context.json` whose
        `INDEX.md` gives no `name` is reported, not skipped silently.
        Folders with `git_repos` additionally register one `product_repo`
        child per alias. Drive recursion still continues: `git_repos`
        declares clones under DuetData/repos; it does not stop workspace
        discovery under the workspace's Drive folder.
        """
        with os.scandir(folder_path) as listing:
            entries = sorted(listing, key=lambda entry: entry.name)
        manifest_path = folder_path / MANIFEST_FILENAME
        before = len(self.errors)
        manifest = read_manifest(folder_path, self.errors, listed_names=(entry.name for entry in entries))

        if manifest is None:
            if parent_id is None:
                self._unavailable[folder_path] = (
                    self.errors[-1]["description"] if len(self.errors) > before else f"missing {MANIFEST_FILENAME}"
                )
                return
            for subfolder in _subfolders(entries, in_workspace=_has_manifest(folder_path)):
                self._visit(subfolder, parent_id)
            return

        unique_name = self._resolve_unique_name(manifest.name, "workspace", manifest_path)
        icon = manifest.icon or ("📦" if manifest.git_repos else "📁")
        relative_path = self._to_relative_path(folder_path)

        workspace_id = self.db.insert_entity(
            Entity(
                id=None,
                type="workspace",
                name=unique_name,
                icon=icon,
                drive_path=relative_path,
                parent_id=parent_id,
                git_url=None,
                meta=manifest.meta,
                ticket_code=manifest.ticket_code,
            )
        )
        self._remember_frontmatter(folder_path / INDEX_FILENAME)

        self._register_reference_repos(manifest, workspace_id, manifest_path)

        if manifest.own_ticket_code:
            self._ticket_codes.setdefault(manifest.own_ticket_code, []).append(
                (unique_name, manifest_path)
            )

        if manifest.git_repos:
            # One product_repo per alias. Do not return here: nested Drive
            # folders may carry their own context.json and must stay visible
            # in the workspace tree.
            for alias, url in manifest.git_repos.items():
                repo_entity_name = f"{alias}.git"
                if self._is_shared_repo(repo_entity_name, url):
                    continue
                resolved_repo_name = self._resolve_unique_name(
                    repo_entity_name, "product_repo", manifest_path
                )
                self.db.insert_entity(
                    Entity(
                        id=None,
                        type="product_repo",
                        name=resolved_repo_name,
                        icon="📂",
                        drive_path=resolved_repo_name,
                        parent_id=workspace_id,
                        git_url=url,
                    )
                )

        for subfolder in _subfolders(entries, in_workspace=True):
            self._visit(subfolder, workspace_id)

    def _remember_frontmatter(self, index_path: Path) -> None:
        """Keep the raw frontmatter of a registered workspace's INDEX.md for the watcher, by real path."""
        try:
            block = frontmatter_block(index_path.read_text(encoding="utf-8"))
        except UnicodeError:  # pragma: no cover — read just succeeded
            return
        if block is not None:
            # Keyed by the real path: file events arrive with symlinks resolved
            # (FSEvents), while roots are configured through them (`~/Google Drive`).
            self.index_frontmatters[normalize_path(os.path.realpath(index_path))] = block

    def _report_ticket_code_collisions(self) -> None:
        """Emit one `ticket_code_collision` per code declared by 2+ workspaces."""
        for code, owners in self._ticket_codes.items():
            if len(owners) < 2:
                continue
            names = ", ".join(name for name, _ in owners)
            self.errors.append({
                "path": str(owners[0][1]),
                "reason_code": "ticket_code_collision",
                "description": (
                    f'Ticket code "{code}" is declared by {len(owners)} workspaces: '
                    f"{names}. Ticket paths with this code do not resolve until "
                    f"only one workspace keeps it"
                ),
            })

    def _register_reference_repos(
        self, manifest: Manifest, parent_id: int, manifest_path: Path | None = None
    ) -> None:
        """Register reference_repo entities from manifest's reference_repos field."""
        if not manifest.reference_repos:
            return

        for ref_name, ref_url in manifest.reference_repos.items():
            ref_entity_name = f"{ref_name}.git"
            if self._is_shared_repo(ref_entity_name, ref_url):
                continue
            resolved_name = self._resolve_unique_name(
                ref_entity_name, "reference_repo", manifest_path
            )
            self.db.insert_entity(
                Entity(
                    id=None,
                    type="reference_repo",
                    name=resolved_name,
                    icon="📚",
                    drive_path=resolved_name,
                    parent_id=parent_id,
                    git_url=ref_url,
                )
            )
