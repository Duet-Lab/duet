"""Scans run one at a time and swap the registry in whole (DUE067).

Before DUE067, an initial scan in one worker thread and a `POST /scan` in another
cleared and filled the same table together: each found the other's rows and
reported them as name collisions, and readers saw a half-built registry.
"""

import asyncio
import json
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import mcp_handler
import duet.core.services.entities as entities_module
from duet.core.db import DatabaseManager, Entity
from mcp_handler import init_services, reset_services
from duet.core.scanner import Scanner
from duet.core.services.entities import EntitiesService
from duet.core.services.orientation import OrientationService

from tests.fixtures import ManifestBuilder


@pytest.fixture
def roots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """Two root workspaces, each with two nested workspaces."""
    folders = []
    for root in ("Alpha", "Beta"):
        root_path = tmp_path / root
        root_path.mkdir()
        ManifestBuilder.workspace(root_path, root)
        for child in ("One", "Two"):
            child_path = root_path / child
            child_path.mkdir()
            ManifestBuilder.workspace(child_path, f"{root} {child}")
        folders.append(root_path)
    # Publishing descriptions must see the same physical roots as the walk.
    for module in ("duet.core.scanner", "duet.core.services.entities"):
        monkeypatch.setattr(f"{module}.get_root_workspace_folders", lambda: [str(f) for f in folders])
    return folders


def slow_walk(monkeypatch: pytest.MonkeyPatch, seconds: float) -> None:
    """Make every visited workspace folder take `seconds`, so scans overlap."""
    original = Scanner._scan_workspace

    def walk(self, path, parent_id):
        time.sleep(seconds)
        return original(self, path, parent_id)

    monkeypatch.setattr(Scanner, "_scan_workspace", walk)


def names(db: DatabaseManager) -> list[str]:
    return sorted(e.name for e in db.get_all_entities())


EXPECTED = ["Alpha", "Alpha One", "Alpha Two", "Beta", "Beta One", "Beta Two"]


class TestReplaceAll:
    def test_swaps_rows_with_fresh_ids_and_remapped_parents(self, db: DatabaseManager) -> None:
        old = db.insert_entity(Entity(None, "workspace", "Old", "", "Old"))
        db.replace_all([
            Entity(1, "workspace", "Root", "", "Root"),
            Entity(2, "workspace", "Child", "", "Root/Child", parent_id=1),
        ])

        rows = {e.name: e for e in db.get_all_entities()}
        assert sorted(rows) == ["Child", "Root"]
        assert rows["Root"].id > old
        assert rows["Child"].parent_id == rows["Root"].id

    def test_a_failed_swap_keeps_the_previous_registry(self, db: DatabaseManager) -> None:
        db.insert_entity(Entity(None, "workspace", "Old", "", "Old"))
        with pytest.raises(ValueError):
            db.replace_all([Entity(2, "workspace", "Orphan", "", "Orphan", parent_id=1)])
        assert names(db) == ["Old"]


class TestScannerStaging:
    def test_readers_see_the_previous_registry_during_a_scan(
        self, db: DatabaseManager, roots: list[Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        Scanner(db).scan()
        seen: list[list[str]] = []
        original = Scanner._scan_workspace

        def walk(self, path, parent_id):
            seen.append(names(db))
            return original(self, path, parent_id)

        monkeypatch.setattr(Scanner, "_scan_workspace", walk)
        Scanner(db).scan()

        assert seen and all(snapshot == EXPECTED for snapshot in seen)
        assert names(db) == EXPECTED

    def test_a_failed_walk_leaves_the_previous_registry(
        self, db: DatabaseManager, roots: list[Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        Scanner(db).scan()

        def broken(self, path, parent_id):
            raise OSError("mount went away")

        monkeypatch.setattr(Scanner, "_scan_workspace", broken)
        with pytest.raises(OSError):
            Scanner(db).scan()
        assert names(db) == EXPECTED


class TestSerializedScans:
    def test_concurrent_scans_report_no_collisions(
        self, db: DatabaseManager, roots: list[Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The startup race: initial scan and POST /scan at the same moment."""
        monkeypatch.setattr(entities_module, "SCAN_DEBOUNCE_SECONDS", 0)
        slow_walk(monkeypatch, 0.02)
        service = EntitiesService(db)
        results: list[dict] = []
        threads = [
            threading.Thread(target=lambda: results.append(service.run_scan())) for _ in range(2)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert [r["status"] for r in results] == ["completed", "completed"]
        assert all(r["errors"] == [] for r in results)
        assert names(db) == EXPECTED

    def test_a_call_during_a_scan_waits_and_then_is_debounced(
        self, db: DatabaseManager, roots: list[Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        slow_walk(monkeypatch, 0.02)
        service = EntitiesService(db)
        first: list[dict] = []
        runner = threading.Thread(target=lambda: first.append(service.run_scan()))
        runner.start()
        time.sleep(0.03)

        second = service.run_scan()

        runner.join()
        assert first[0]["status"] == "completed"
        assert second == {"status": "skipped", "entities_count": 0, "errors": [], "reason": "recent_scan"}

    def test_callers_waiting_together_share_the_scan_that_started_after_them(
        self, db: DatabaseManager, roots: list[Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(entities_module, "SCAN_DEBOUNCE_SECONDS", 0)
        slow_walk(monkeypatch, 0.02)
        scans = 0
        original_scan = Scanner.scan

        def counted(self):
            nonlocal scans
            scans += 1
            return original_scan(self)

        monkeypatch.setattr(Scanner, "scan", counted)
        service = EntitiesService(db)
        running = threading.Thread(target=service.run_scan)
        running.start()
        time.sleep(0.03)
        waiting: list[dict] = []
        waiters = [threading.Thread(target=lambda: waiting.append(service.run_scan())) for _ in range(3)]
        for t in waiters:
            t.start()
        running.join()
        for t in waiters:
            t.join()

        assert scans == 2
        assert [r["status"] for r in waiting] == ["completed"] * 3
        assert all(r["entities_count"] == len(EXPECTED) for r in waiting)


class TestForcedScan:
    def test_force_passes_the_debounce(self, db: DatabaseManager, roots: list[Path]) -> None:
        service = EntitiesService(db)
        assert service.run_scan()["status"] == "completed"
        ManifestBuilder.workspace(roots[0] / "Three", "Alpha Three")
        assert service.run_scan()["status"] == "skipped"
        assert service.run_scan(force=True)["status"] == "completed"
        assert "Alpha Three" in names(db)

    def test_force_waits_for_a_running_scan_and_then_scans_itself(
        self, db: DatabaseManager, roots: list[Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        slow_walk(monkeypatch, 0.05)
        service = EntitiesService(db)
        running = threading.Thread(target=service.run_scan)
        running.start()
        while not service._scan_lock.locked():
            time.sleep(0.001)
        time.sleep(0.1)  # The running scan is past the first folders by now.
        (roots[0] / "INDEX.md").write_text(
            "---\nname: Alpha\nticket-code: ALP\n---\n", encoding="utf-8")
        service.run_scan(force=True)
        running.join()
        assert db.find_by_name("Alpha").ticket_code == "ALP"


class TestScanCache:
    def test_every_completed_scan_writes_the_cache(
        self, db: DatabaseManager, roots: list[Path], tmp_path: Path
    ) -> None:
        cache = tmp_path / "cache"
        cache.mkdir()
        EntitiesService(db, cache_dir=cache).run_scan()

        scan = json.loads((cache / "scan.json").read_text(encoding="utf-8"))
        workspaces = json.loads((cache / "workspaces.json").read_text(encoding="utf-8"))["workspaces"]
        assert scan["status"] == "completed" and scan["entities_count"] == len(EXPECTED)
        assert sorted(w["name"] for w in workspaces) == EXPECTED

    def test_the_mcp_scan_tool_writes_the_cache_too(
        self, db: DatabaseManager, roots: list[Path], tmp_path: Path
    ) -> None:
        cache = tmp_path / "cache"
        cache.mkdir()
        init_services(OrientationService(db), EntitiesService(db, cache_dir=cache), time.time())
        try:
            asyncio.run(mcp_handler.scan())
        finally:
            reset_services()
        assert json.loads((cache / "scan.json").read_text(encoding="utf-8"))["status"] == "completed"


class TestConsistentReads:
    """A scan that swaps the registry mid-operation must not split one answer (review F1)."""

    def test_orientation_survives_a_swap_between_its_reads(
        self, db: DatabaseManager, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = tmp_path / "Root"
        desk = root / "Desk"
        desk.mkdir(parents=True)
        ManifestBuilder.workspace(root, "Root", ticket_code="ABC")
        ManifestBuilder.workspace(desk, "Desk", ticket_code="inherit")
        for module in ("duet.core.scanner", "duet.core.services.orientation"):
            monkeypatch.setattr(f"{module}.get_root_workspace_folders", lambda: [str(root)])
        Scanner(db).scan()
        service = OrientationService(db)

        original_chain = DatabaseManager.get_entity_chain
        swapped = []

        def chain_after_a_scan(self, entity_id):
            # Swap right where the reviewer's run split the answer: after
            # _orientation_context resolved the workspace, before its chain.
            if not swapped and sys._getframe(1).f_code.co_name == "_render_workspace":
                worker = threading.Thread(target=lambda: Scanner(db).scan())
                worker.start()
                worker.join()
                swapped.append(True)
            return original_chain(self, entity_id)

        monkeypatch.setattr(DatabaseManager, "get_entity_chain", chain_after_a_scan)
        answer = service.get_orientation(str(desk))

        assert swapped
        assert "**Ticket code:** `ABC`, inherited from `@Root`" in answer

    def test_a_snapshot_keeps_reading_the_registry_it_started_with(
        self, db: DatabaseManager
    ) -> None:
        old = db.insert_entity(Entity(None, "workspace", "Old", "", "Old"))
        with db.snapshot():
            db.replace_all([Entity(1, "workspace", "New", "", "New")])
            assert db.get_entity(old).name == "Old"
            assert names(db) == ["Old"]
        assert names(db) == ["New"]


class TestWorkspacesCachePublishing:
    """GET /workspaces and a scan both write workspaces.json (review F2)."""

    def test_a_get_cannot_overwrite_a_newer_scan_cache(
        self, db: DatabaseManager, roots: list[Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        cache = tmp_path / "cache"
        cache.mkdir()
        service = EntitiesService(db, cache_dir=cache)
        service.run_scan()
        (roots[0] / "INDEX.md").unlink()
        ManifestBuilder.workspace(roots[0], "Renamed")

        original_get = EntitiesService.get_workspaces
        scan_done = threading.Event()
        scanner_thread: list[threading.Thread] = []

        def get_then_let_a_scan_run(self):
            result = original_get(self)
            if threading.current_thread() is threading.main_thread() and not scanner_thread:
                monkeypatch.setattr(entities_module, "SCAN_DEBOUNCE_SECONDS", 0)
                worker = threading.Thread(target=lambda: (service.run_scan(), scan_done.set()))
                scanner_thread.append(worker)
                worker.start()
                # The scan's publish must wait for this one; give it the chance to try.
                assert not scan_done.wait(0.3)
            return result

        monkeypatch.setattr(EntitiesService, "get_workspaces", get_then_let_a_scan_run)
        service.publish_workspaces()
        scanner_thread[0].join()

        cached = json.loads((cache / "workspaces.json").read_text(encoding="utf-8"))["workspaces"]
        assert "Renamed" in {w["name"] for w in cached}


class TestMcpScanWatcher:
    """The MCP scan goes through the server's scan, which aligns the watcher (review F4)."""

    def test_the_mcp_tool_uses_the_registered_scan_runner(self, db: DatabaseManager) -> None:
        calls = []

        async def runner() -> dict:
            calls.append(True)
            return {"status": "completed", "entities_count": 0, "errors": []}

        init_services(OrientationService(db), EntitiesService(db), time.time())
        mcp_handler.set_scan_runner(runner)
        try:
            assert asyncio.run(mcp_handler.scan())["status"] == "completed"
        finally:
            reset_services()
        assert calls == [True]

    @pytest.mark.parametrize("status", ["completed", "skipped"])
    def test_the_server_scan_aligns_the_watcher_even_when_skipped(
        self, status: str, db: DatabaseManager, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import server

        class Service:
            def run_scan(self) -> dict:
                return {"status": status, "entities_count": 0, "errors": []}

        class Watcher:
            folders: list[list[str]] = []

            def maybe_restart(self, folders: list[str]) -> None:
                self.folders.append(folders)

        watcher = Watcher()
        monkeypatch.setattr(server, "get_entities_service", lambda: Service())
        monkeypatch.setattr(server, "_watcher", watcher)
        monkeypatch.setattr(server, "get_root_workspace_folders", lambda: ["/NewRoot"])

        asyncio.run(server.run_scan_with_cache())

        assert watcher.folders == [["/NewRoot"]]


class TestStartupWatcher:
    """Startup leaves the watcher on the roots current after its scan (round 2 F1)."""

    def run_startup(self, db, monkeypatch, settings: list[list[str]], change_during_scan: bool) -> list[str]:
        import server
        from watcher import ManifestWatcher

        monkeypatch.setattr(entities_module, "SCAN_DEBOUNCE_SECONDS", 0)
        current = settings[0]
        read_roots = lambda: list(current)  # noqa: E731
        for module in ("duet.core.scanner", "server"):
            monkeypatch.setattr(f"{module}.get_root_workspace_folders", read_roots)
        if change_during_scan:
            original = Scanner.scan

            def scan_then_change_roots(self):
                nonlocal current
                current = settings[1]
                return original(self)

            monkeypatch.setattr(Scanner, "scan", scan_then_change_roots)
        service = EntitiesService(db)
        monkeypatch.setattr(server, "get_entities_service", lambda: service)

        async def startup() -> list[str]:
            watcher = ManifestWatcher(on_scan=lambda: None)
            monkeypatch.setattr(server, "_watcher", watcher)
            try:
                await server._initial_scan_and_watch()
                return watcher.watched_folders
            finally:
                watcher.stop()

        return asyncio.run(startup())

    def test_a_change_of_roots_during_the_initial_scan_is_kept(
        self, db: DatabaseManager, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        old, new = tmp_path / "OldRoot", tmp_path / "NewRoot"
        for root in (old, new):
            root.mkdir()
            ManifestBuilder.workspace(root, root.name)

        watched = self.run_startup(db, monkeypatch, [[str(old)], [str(new)]], True)

        assert watched == [str(new)]
        assert names(db) == ["NewRoot"]

    def test_an_ordinary_start_watches_the_roots(
        self, db: DatabaseManager, roots: list[Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        folders = [str(r) for r in roots]
        assert self.run_startup(db, monkeypatch, [folders], False) == folders
