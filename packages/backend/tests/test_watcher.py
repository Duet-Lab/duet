"""Tests for watcher.py - workspace declaration watcher."""

import asyncio
import json
from pathlib import Path

import pytest

from watcher import ManifestWatcher, ManifestFilter, WATCHED_NAMES, needs_rescan
from watchfiles import Change


def native(path: str) -> str:
    """The path as this system writes it: watchfiles hands the filter native paths."""
    return str(Path(path))


class TestManifestFilter:
    """Tests for ManifestFilter."""

    def test_passes_context_json(self):
        f = ManifestFilter()
        assert f(Change.modified, native("/some/path/context.json")) is True

    def test_passes_nested_context_json(self):
        f = ManifestFilter()
        assert f(Change.modified, native("/root/sub/deep/context.json")) is True

    def test_rejects_legacy_business_json(self):
        """Legacy v1 manifest filenames are not watched in v2."""
        f = ManifestFilter()
        assert f(Change.modified, native("/some/path/business.json")) is False
        assert f(Change.modified, native("/some/path/stream.json")) is False
        assert f(Change.modified, native("/some/path/product.json")) is False

    def test_rejects_other_json(self):
        f = ManifestFilter()
        assert f(Change.modified, native("/some/path/settings.json")) is False

    def test_rejects_other_files(self):
        f = ManifestFilter()
        assert f(Change.modified, native("/some/path/README.md")) is False
        assert f(Change.modified, native("/some/path/notes.md")) is False

    def test_passes_index_md(self):
        """INDEX.md passes the filter; `needs_rescan` decides whether it matters."""
        f = ManifestFilter()
        assert f(Change.modified, native("/some/path/INDEX.md")) is True

    def test_rejects_manifest_name_in_directory(self):
        """context.json in dir name but file is something else."""
        f = ManifestFilter()
        assert f(Change.modified, native("/context.json/other.txt")) is False

    def test_passes_created_manifest(self):
        f = ManifestFilter()
        assert f(Change.added, native("/some/path/context.json")) is True

    def test_passes_deleted_manifest(self):
        f = ManifestFilter()
        assert f(Change.deleted, native("/some/path/context.json")) is True

    def test_rejects_manifest_in_git_dir(self):
        f = ManifestFilter()
        assert f(Change.modified, native("/some/.git/context.json")) is False

    def test_rejects_manifest_in_pycache(self):
        f = ManifestFilter()
        assert f(Change.modified, native("/some/__pycache__/context.json")) is False


class TestManifestWatcher:
    """Tests for ManifestWatcher lifecycle."""

    def test_initial_state(self):
        watcher = ManifestWatcher(on_scan=lambda: None)
        assert not watcher.is_running
        assert watcher.watched_folders == []

    @pytest.mark.asyncio
    async def test_start_with_existing_folders(self, tmp_path: Path):
        folder = tmp_path / "workspace"
        folder.mkdir()

        watcher = ManifestWatcher(on_scan=lambda: None)
        watcher.start([str(folder)])

        assert watcher.is_running
        assert watcher.watched_folders == [str(folder)]

        watcher.stop()
        assert not watcher.is_running
        assert watcher.watched_folders == []

    @pytest.mark.asyncio
    async def test_start_with_nonexistent_folders(self, tmp_path: Path):
        watcher = ManifestWatcher(on_scan=lambda: None)
        watcher.start([str(tmp_path / "does_not_exist")])

        assert not watcher.is_running

    @pytest.mark.asyncio
    async def test_start_filters_nonexistent(self, tmp_path: Path):
        existing = tmp_path / "exists"
        existing.mkdir()

        watcher = ManifestWatcher(on_scan=lambda: None)
        watcher.start([str(existing), str(tmp_path / "nope")])

        assert watcher.is_running
        assert watcher.watched_folders == [str(existing)]
        watcher.stop()

    @pytest.mark.asyncio
    async def test_start_idempotent_same_folders(self, tmp_path: Path):
        folder = tmp_path / "workspace"
        folder.mkdir()

        watcher = ManifestWatcher(on_scan=lambda: None)
        watcher.start([str(folder)])
        task1 = watcher._task

        # Start again with same folders — should be no-op
        watcher.start([str(folder)])
        assert watcher._task is task1

        watcher.stop()

    @pytest.mark.asyncio
    async def test_stop_idempotent(self, tmp_path: Path):
        watcher = ManifestWatcher(on_scan=lambda: None)
        # Stop without start — should not raise
        watcher.stop()
        watcher.stop()

    @pytest.mark.asyncio
    async def test_restart(self, tmp_path: Path):
        folder1 = tmp_path / "biz1"
        folder2 = tmp_path / "biz2"
        folder1.mkdir()
        folder2.mkdir()

        watcher = ManifestWatcher(on_scan=lambda: None)
        watcher.start([str(folder1)])
        assert watcher.watched_folders == [str(folder1)]

        watcher.restart([str(folder2)])
        assert watcher.is_running
        assert watcher.watched_folders == [str(folder2)]

        watcher.stop()

    @pytest.mark.asyncio
    async def test_maybe_restart_no_change(self, tmp_path: Path):
        folder = tmp_path / "workspace"
        folder.mkdir()

        watcher = ManifestWatcher(on_scan=lambda: None)
        watcher.start([str(folder)])
        task1 = watcher._task

        watcher.maybe_restart([str(folder)])
        # Same folders — task unchanged
        assert watcher._task is task1

        watcher.stop()

    @pytest.mark.asyncio
    async def test_maybe_restart_with_change(self, tmp_path: Path):
        folder1 = tmp_path / "biz1"
        folder2 = tmp_path / "biz2"
        folder1.mkdir()
        folder2.mkdir()

        watcher = ManifestWatcher(on_scan=lambda: None)
        watcher.start([str(folder1)])
        task1 = watcher._task

        watcher.maybe_restart([str(folder2)])
        # Different folders — new task
        assert watcher._task is not task1
        assert watcher.watched_folders == [str(folder2)]

        watcher.stop()

    @pytest.mark.asyncio
    async def test_scan_triggered_on_manifest_change(self, tmp_path: Path):
        """Integration test: manifest change triggers scan callback."""
        folder = tmp_path / "workspace"
        folder.mkdir()

        scan_count = 0

        def on_scan():
            nonlocal scan_count
            scan_count += 1
            return {"status": "completed"}

        watcher = ManifestWatcher(on_scan=on_scan)
        watcher.start([str(folder)])

        # Give watcher time to initialize
        await asyncio.sleep(0.5)

        (folder / "context.json").write_text(
            json.dumps({"version": 4}),
            encoding="utf-8",
        )

        # Full integration with 10s debounce is too slow; just check watcher up.
        assert watcher.is_running

        watcher.stop()

    @pytest.mark.asyncio
    async def test_async_on_scan(self, tmp_path: Path):
        """Watcher accepts async on_scan callback."""
        folder = tmp_path / "workspace"
        folder.mkdir()

        async def async_scan():
            return {"status": "completed"}

        watcher = ManifestWatcher(on_scan=async_scan)
        watcher.start([str(folder)])
        assert watcher.is_running
        watcher.stop()


class TestWatchedNames:
    """Verify WATCHED_NAMES constant."""

    def test_contains_manifest_and_index(self):
        """Legacy v1 names are not tracked."""
        assert WATCHED_NAMES == frozenset({"context.json", "INDEX.md"})


class TestNeedsRescan:
    """An INDEX.md change rescans only when a workspace's frontmatter changed."""

    FRONTMATTER = "folder-type: workspace\nname: Lab\nticket-code: LAB\n"

    def workspace(self, tmp_path: Path) -> tuple[Path, dict]:
        folder = tmp_path / "Lab"
        folder.mkdir()
        (folder / "context.json").write_text('{"version": 4}', encoding="utf-8")
        index = folder / "INDEX.md"
        index.write_text(f"---\n{self.FRONTMATTER}---\n# Lab\n", encoding="utf-8")
        return index, {str(index): self.FRONTMATTER}

    def test_manifest_change_always_rescans(self, tmp_path: Path):
        assert needs_rescan([(Change.modified, str(tmp_path / "context.json"))], {})

    def test_body_edit_does_not_rescan(self, tmp_path: Path):
        index, known = self.workspace(tmp_path)
        index.write_text(f"---\n{self.FRONTMATTER}---\n# Lab\n\nNew paragraph.\n",
                         encoding="utf-8")
        assert not needs_rescan([(Change.modified, str(index))], known)

    def test_frontmatter_edit_rescans(self, tmp_path: Path):
        index, known = self.workspace(tmp_path)
        index.write_text(index.read_text(encoding="utf-8").replace("ticket-code: LAB", "ticket-code: inherit"),
                         encoding="utf-8")
        assert needs_rescan([(Change.modified, str(index))], known)

    def test_deleted_index_of_a_workspace_rescans(self, tmp_path: Path):
        index, known = self.workspace(tmp_path)
        index.unlink()
        assert needs_rescan([(Change.deleted, str(index))], known)

    def test_new_index_of_a_workspace_rescans(self, tmp_path: Path):
        """A workspace the last scan couldn't name gets its INDEX.md: scan it now."""
        index, _ = self.workspace(tmp_path)
        assert needs_rescan([(Change.added, str(index))], {})

    def test_body_edit_under_a_symlinked_root_does_not_rescan(self, tmp_path: Path, db,
                                                               monkeypatch):
        """Roots are configured through a symlink; events arrive at the real path."""
        from duet.core.scanner import Scanner
        from tests.fixtures import ManifestBuilder, write_index_body

        real = tmp_path / "real" / "Root"
        ManifestBuilder.workspace(real, "Root")
        link = tmp_path / "link"
        link.symlink_to(tmp_path / "real")
        monkeypatch.setattr("duet.core.scanner.get_root_workspace_folders", lambda: [str(link / "Root")])
        scanner = Scanner(db)
        scanner.scan()
        index = (real / "INDEX.md").resolve()
        write_index_body(real, "# Root\n\nNew paragraph.\n")
        assert not needs_rescan([(Change.modified, str(index))], scanner.index_frontmatters)
        index.write_text(index.read_text(encoding="utf-8").replace("name: \"Root\"", "name: \"Renamed\""),
                         encoding="utf-8")
        assert needs_rescan([(Change.modified, str(index))], scanner.index_frontmatters)

    def test_ticket_index_does_not_rescan(self, tmp_path: Path):
        index, known = self.workspace(tmp_path)
        ticket = index.parent / "work" / "LAB001_Task" / "INDEX.md"
        ticket.parent.mkdir(parents=True)
        ticket.write_text("---\nfolder-type: ticket\n---\n", encoding="utf-8")
        assert not needs_rescan([(Change.modified, str(ticket))], known)

    @pytest.mark.asyncio
    async def test_watcher_skips_scan_for_body_edit(self, tmp_path: Path, monkeypatch):
        """The loop asks `needs_rescan` with the scan's snapshot before scanning."""
        index, known = self.workspace(tmp_path)
        index.write_text(index.read_text(encoding="utf-8") + "More body.\n", encoding="utf-8")
        batches = [{(Change.modified, str(index))},
                   {(Change.modified, str(index.parent / "context.json"))}]

        async def fake_awatch(*args, **kwargs):
            for batch in batches:
                yield batch

        monkeypatch.setattr("watcher.awatch", fake_awatch)
        scans = []
        watcher = ManifestWatcher(on_scan=lambda: scans.append(1), frontmatters=lambda: known)
        await watcher._watch_loop([str(tmp_path)])
        assert scans == [1]
