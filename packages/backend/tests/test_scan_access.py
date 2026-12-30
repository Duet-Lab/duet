"""A failed walk must leave the previous registry, caches and watcher snapshot intact."""

import os
from pathlib import Path

import pytest

import mcp_handler
import server
from duet.core.access import AccessError
from duet.core.services.entities import EntitiesService
from tests.fixtures.filesystem import ManifestBuilder


@pytest.fixture
def catalog(db, duet_data_builder, monkeypatch):
    setup = duet_data_builder.add_root_workspace("Studio").add_root_workspace("Library")
    data = setup.build(monkeypatch)
    left, right = setup.get_root_workspace_path(0), setup.get_root_workspace_path(1)
    for root in (left, right):
        ManifestBuilder.workspace(root / "Desk", f"{root.name}Desk")
    service = EntitiesService(db, cache_dir=data / "data")
    service.run_scan()
    return service, left, right


def snapshot(service):
    files = {p.name: p.read_bytes() for p in service.cache_dir.glob("*.json")}
    assert set(files) == {"scan.json", "projects.json", "workspaces.json"}
    return service.db.get_all_entities(), files, dict(service.index_frontmatters)


@pytest.mark.parametrize("blocked", ["directory", "context.json", "INDEX.md"])
def test_subtree_access_lost_during_scan(catalog, monkeypatch, blocked):
    service, left, right = catalog
    before = snapshot(service)
    targets = [root / "Desk" for root in (left, right)]
    real_scandir, real_open = os.scandir, Path.open

    def scandir(path):
        if blocked == "directory" and Path(path) in targets:
            raise PermissionError(13, "Permission denied", str(path))
        return real_scandir(path)

    def open_file(path, *args, **kwargs):
        if path.parent in targets and path.name == blocked:
            raise PermissionError(13, "Permission denied", str(path))
        return real_open(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "scandir", scandir)
        patch.setattr(Path, "open", open_file)
        with pytest.raises(AccessError) as error:
            service.run_scan(force=True)
        assert all(str(target) in str(error.value) for target in targets)
    assert snapshot(service) == before
    assert service.run_scan(force=True)["entities_count"] == 4


def test_a_root_disappears_while_another_is_being_scanned(catalog, monkeypatch):
    service, left, right = catalog
    before = snapshot(service)
    original = os.scandir

    def disconnect(path):
        if Path(path) == right:
            left.rename(left.with_name("Offline"))
        return original(path)

    monkeypatch.setattr(os, "scandir", disconnect)
    with pytest.raises(AccessError, match="Studio"):
        service.run_scan(force=True)
    assert snapshot(service) == before
    assert len(service.publish_projects()) == 4
    assert snapshot(service) == before


def test_empty_configuration_cannot_erase_the_catalog(catalog, monkeypatch):
    service, _, _ = catalog
    before = snapshot(service)
    monkeypatch.setattr("duet.core.scanner.get_root_workspace_folders", lambda: [])
    with pytest.raises(AccessError, match="No project roots"):
        service.run_scan(force=True)
    assert snapshot(service) == before


@pytest.mark.asyncio
async def test_startup_http_and_mcp_keep_the_previous_snapshot(catalog, client, monkeypatch):
    service, left, right = catalog
    before = snapshot(service)
    left.rename(left.with_name("Offline"))
    right.rename(right.with_name("Detached"))
    monkeypatch.setattr("duet.core.services.entities.SCAN_DEBOUNCE_SECONDS", 0)
    monkeypatch.setattr(server, "get_entities_service", lambda: service)
    monkeypatch.setattr(mcp_handler, "_entities_service", service)
    await server._initial_scan_and_watch()
    response = await client.post("/scan")
    assert response.status_code == 503 and response.json()["code"] == "UNAVAILABLE"
    assert all(str(path) in response.json()["error"] for path in (left, right))
    with pytest.raises(AccessError, match="Library"):
        await mcp_handler.scan()
    assert snapshot(service) == before


@pytest.mark.parametrize("name", ["context.json", "INDEX.md"])
def test_declaration_disappears_between_listing_and_reading(catalog, monkeypatch, name):
    service, left, _ = catalog
    before = snapshot(service)
    target = left / "Desk" / name
    original = Path.open

    def vanish(path, *args, **kwargs):
        if path == target:
            raise FileNotFoundError(2, "File disappeared", str(path))
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", vanish)
    with pytest.raises(AccessError, match=name):
        service.run_scan(force=True)
    assert snapshot(service) == before


def test_an_unfinished_nested_project_is_not_a_denied_file(catalog):
    service, left, _ = catalog
    parent = left / "Draft"
    ManifestBuilder.workspace(parent / "Inner", "Inner")
    (parent / "context.json").write_text('{"version":4}', encoding="utf-8")
    result = service.run_scan(force=True)
    assert [error["reason_code"] for error in result["errors"]] == ["missing_workspace_name"]
    assert service.db.find_by_name("Inner").parent_id == service.db.find_by_name("Studio").id


@pytest.mark.asyncio
async def test_settings_become_unreadable_between_scans(catalog, client, monkeypatch):
    service, _, _ = catalog
    before = snapshot(service)

    def blocked():
        raise PermissionError(13, "Permission denied", "settings.json")

    monkeypatch.setattr("duet.core.scanner.get_root_workspace_folders", blocked)
    monkeypatch.setattr("duet.core.services.entities.SCAN_DEBOUNCE_SECONDS", 0)
    monkeypatch.setattr(server, "get_entities_service", lambda: service)
    response = await client.post("/scan")
    assert response.status_code == 503 and response.json()["code"] == "UNAVAILABLE"
    assert "Cannot determine the project roots" in response.json()["error"]
    assert "settings.json" in response.json()["error"]
    assert snapshot(service) == before
