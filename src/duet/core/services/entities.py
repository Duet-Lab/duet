"""Entities service.

Lists the registered workspaces (`GET /workspaces`, `workspace_tree`) and
runs the hierarchy scan.
"""

import logging
import threading
import time
from pathlib import Path

from duet import locks
from duet.core.config import get_repos_path, get_root_workspace_folders
from duet.core.db import DatabaseManager, Entity
from duet.core.fileio import atomic_write_json
from duet.core.description import read_workspace_description
from duet.core.scanner import Scanner, make_scan_result
from duet.core.services.manifest import MANIFEST_FILENAME, read_manifest, read_reference_repos


# Minimum interval between scans (seconds)
SCAN_DEBOUNCE_SECONDS = 5

logger = logging.getLogger(__name__)


class EntitiesService:
    """Service for entity operations."""

    def __init__(self, db: DatabaseManager, cache_dir: Path | None = None):
        """
        Args:
            db: The entity registry.
            cache_dir: Where each completed scan writes `scan.json` and
                `workspaces.json` (`DuetData/data`); None writes no cache.
        """
        self.db = db
        self.cache_dir = cache_dir
        # One scan at a time: every caller (HTTP, MCP, watcher, startup) goes
        # through run_scan, and concurrent scans would interleave their results.
        self._scan_lock = threading.Lock()
        # workspaces.json has two writers, a completed scan and GET /workspaces;
        # each reads the registry and writes the file under this lock, so an
        # older registry never overwrites a newer one.
        self._publish_lock = threading.Lock()
        self._last_scan_time: float = 0
        self._last_scan_started: float = 0
        self._last_result: dict | None = None
        # INDEX.md path → raw frontmatter of every workspace the last
        # completed scan registered; the watcher compares against it.
        self.index_frontmatters: dict[str, str] = {}

    def get_workspaces(self) -> list[dict]:
        """Get all workspace entities (excludes product_repo, reference_repo).

        Returns flat list in canonical UI order, assembled here (not at the
        DB layer — `id` is identity, not order):
        - roots emitted in `root_workspace_folders` order (settings.json is
          the declarative source — we walk it and pick each matching root);
        - everything else appended alphabetically by `name`.

        Clients filter by `parent_id` and preserve the API order.
        """
        entities = self.db.get_workspaces()
        path_lookup = self._build_path_lookup()

        by_drive_path = {e.drive_path: e for e in entities}
        ordered: list[Entity] = []
        emitted_ids: set[int] = set()

        for folder in get_root_workspace_folders():
            root = by_drive_path.get(Path(folder).name)
            if root is not None and root.parent_id is None and root.id is not None:
                ordered.append(root)
                emitted_ids.add(root.id)

        remainder = sorted(
            (e for e in entities if e.id not in emitted_ids),
            key=lambda e: e.name,
        )
        ordered.extend(remainder)

        return [self._entity_to_dict(e, path_lookup) for e in ordered]

    def run_scan(self, force: bool = False) -> dict:
        """Run full hierarchy scan, one at a time. Blocking; run it in a worker thread.

        A call made while another scan runs waits for it. Then, if a scan that
        started after this call has completed, its result is returned: that scan
        saw everything this call asked for. Otherwise, if the last scan ended
        less than 5 seconds ago, returns {"status": "skipped", "reason":
        "recent_scan"}; else it scans. A completed scan writes the cache files
        before the next scan can start, so they always describe the registry.

        With `force`, the call always scans once its turn comes. It is for a
        caller that has just changed a declaration and needs it in the registry.

        Returns scan statistics with `duration_ms` for a scan that ran.
        """
        requested_at = time.time()
        with self._scan_lock, locks.resource("project-scan.lock"):
            if not force:
                if self._last_result is not None and self._last_scan_started >= requested_at:
                    return {**self._last_result, "errors": list(self._last_result["errors"])}
                if time.time() - self._last_scan_time < SCAN_DEBOUNCE_SECONDS:
                    return make_scan_result("skipped", reason="recent_scan")

            started = time.time()
            scanner = Scanner(self.db)
            result = scanner.scan()
            self._last_scan_time = time.time()
            result["duration_ms"] = int((self._last_scan_time - started) * 1000)
            if result.get("status") == "completed":
                self.index_frontmatters = dict(scanner.index_frontmatters)
                self._last_scan_started = started
                self._last_result = result
                self._write_cache(result)

            return result

    def publish_workspaces(self) -> list[dict]:
        """Read the registered projects and write them to `projects.json` and `workspaces.json`.

        The read and the write happen under one lock shared with the scan's
        cache write, so the files end up describing the newest registry.
        Blocking (the descriptions are read from INDEX.md files); run it in a
        worker thread.
        """
        try:
            # A running scan already owns publication. GET must still be
            # able to read the previous snapshot while it walks the roots.
            with locks.resource("project-scan.lock", timeout=0), self._publish_lock:
                workspaces = self.get_workspaces()
                if any(row.get("manifest_error") for row in workspaces):
                    # A GET can report unavailable projects but must not
                    # overwrite the last complete description on disk.
                    return workspaces
                self._write_json("projects.json", {"projects": workspaces})
                self._write_json("workspaces.json", {"workspaces": workspaces})
                return workspaces
        except locks.Busy:
            return self.get_workspaces()

    get_projects = get_workspaces
    publish_projects = publish_workspaces

    def _write_cache(self, result: dict) -> None:
        """Write `scan.json` and `workspaces.json` for the file-watching clients."""
        if self.cache_dir is None:
            return
        self._write_json("scan.json", result)
        self.publish_workspaces()

    def _write_json(self, name: str, data: dict) -> None:
        if self.cache_dir is None:
            return
        try:
            atomic_write_json(self.cache_dir / name, data)
        except Exception as e:
            logger.warning(f"Failed to write the {name} cache: {e}")

    @staticmethod
    def _build_path_lookup() -> dict:
        """Build lookup for resolving relative drive_path to absolute path."""
        root_folders = get_root_workspace_folders()
        bf_lookup = {}
        for folder in root_folders:
            p = Path(folder)
            bf_lookup[p.name] = p
        return {
            "root_workspace_folders": bf_lookup,
            "repos_path": get_repos_path(),
        }

    @staticmethod
    def _resolve_absolute_path(drive_path: str | None, path_lookup: dict) -> str | None:
        """Resolve relative drive_path to absolute filesystem path.

        Algorithm:
        1. Split first segment of drive_path (root workspace folder name)
        2. Match against root workspace folder names → folder / rest
        3. If no match, try repos_path / drive_path (paths under cloned repos)
        4. If neither → None
        """
        if not drive_path:
            return None

        parts = drive_path.split("/", 1)
        first_segment = parts[0]
        rest = parts[1] if len(parts) > 1 else None

        bf = path_lookup["root_workspace_folders"].get(first_segment)
        if bf:
            if rest:
                return str(bf / rest)
            return str(bf)

        repos_path = path_lookup["repos_path"]
        if repos_path:
            return str(repos_path / drive_path)

        return None

    @staticmethod
    def _entity_to_dict(entity: Entity, path_lookup: dict | None = None) -> dict:
        """Convert a workspace Entity to a `WorkspaceEntity` dict for the API.

        Besides the registry fields, it surfaces live workspace metadata:
        - `git_repos` — alias→URL map; `null` when manifest has none.
        - `reference_repos` — name→URL map; `null` when manifest has none.
        - `description` — the explicit description in INDEX.md frontmatter.
        - `ticket_code` — `ticket-code` as the last scan read it: a code,
          `"inherit"`, or `null`.
        - `workspace_type` — `"ordinary"` or `"agent"`; `null` when the
          declarations can't be read now, and then `manifest_error` says why.
        """
        absolute_path = None
        if path_lookup is not None:
            absolute_path = EntitiesService._resolve_absolute_path(
                entity.drive_path, path_lookup
            )

        git_repos: dict[str, str] | None = None
        ref_repos: dict[str, str] | None = None
        description: str | None = None
        manifest_error: str | None = None

        if entity.type == "workspace" and absolute_path:
            errors: list[dict] = []
            manifest = read_manifest(absolute_path, errors)
            if manifest is None:
                # The reader reports what stopped it last; a missing manifest it doesn't report.
                manifest_error = (errors[-1]["description"] if errors
                                  else f"{MANIFEST_FILENAME} is missing at {absolute_path}")
            else:
                if manifest.git_repos:
                    git_repos = dict(manifest.git_repos)
                if manifest.reference_repos:
                    ref_repos = dict(manifest.reference_repos)
            description = read_workspace_description(Path(absolute_path))
        elif entity.type == "workspace":
            # Fallback path for projects whose absolute path didn't resolve —
            # reference_repos still comes from the raw helper for parity.
            ref_repos = read_reference_repos(absolute_path)
            manifest_error = f"{entity.drive_path} is in none of the root project folders"

        return {
            "id": str(entity.id),
            "type": entity.type,
            "name": entity.name,
            "icon": entity.icon,
            "path": entity.drive_path,
            "absolute_path": absolute_path,
            "parent_id": str(entity.parent_id) if entity.parent_id else None,
            "meta": entity.meta,
            "description": description,
            "git_repos": git_repos,
            "reference_repos": ref_repos,
            "ticket_code": entity.ticket_code,
            "manifest_error": manifest_error,
        }
