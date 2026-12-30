"""Shared fixtures for backend tests.

This module provides centralized fixtures for all tests:
- duet_data: DuetData + DuetConfig + pointer structure
- db: DatabaseManager instance
- client: Async HTTP test client

New architecture:
- Creates DuetData, DuetConfig, and pointer file
- Sets DUET_POINTER_FILE env variable for tests
- Resets config cache between tests

All fixtures use tmp_path for isolation between tests.
"""

import json
import os
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

# Add parent to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent))

from duet import locks
from duet.core import config
from duet.core.db import DatabaseManager
from mcp_handler import init_services, reset_services
from server import create_app
from duet.core.services.entities import EntitiesService
from duet.core.services.orientation import OrientationService

from tests.fixtures import DuetDataBuilder, EntityFactory


# Re-export fixtures for convenience
__all__ = ["EntityFactory", "DuetDataBuilder"]


@pytest.fixture(scope="session", autouse=True)
def local_locks(tmp_path_factory):
    """Exercise the same file locks as the server, never the user's profile."""
    locks.configure(tmp_path_factory.mktemp("DuetData"))


@pytest.fixture
def duet_data_builder(tmp_path: Path) -> DuetDataBuilder:
    """Return DuetDataBuilder for custom DuetData setup.

    Usage in tests:
        def test_something(duet_data_builder):
            builder = duet_data_builder
            builder.with_version("2.0.0")
            builder.add_root_workspace("MyWorkspace")
            path = builder.build()
    """
    return DuetDataBuilder(tmp_path)


@pytest.fixture
def duet_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Create DuetData + DuetConfig + pointer structure.

    Creates:
    - DuetData/ with ai-instructions/, data/, backend/VERSION
    - DuetConfig/ with settings.json, test_machine.json
    - .org.ve68.duet pointer file

    Sets DUET_POINTER_FILE env variable for config module.
    Resets config cache before and after test.

    Returns path to DuetData root.
    """
    builder = DuetDataBuilder(tmp_path)
    duet_data_path = builder.build()

    # Set pointer file path for config module
    monkeypatch.setenv("DUET_POINTER_FILE", str(builder.pointer_path))

    # Reset config cache to pick up new pointer
    config.reset_cache()

    yield duet_data_path

    # Reset config cache after test
    config.reset_cache()


@pytest.fixture
def db(duet_data: Path) -> Iterator[DatabaseManager]:
    """Create DatabaseManager instance with temporary database.

    Database is created in duet_data/data/test.db and closed after the test:
    Windows doesn't remove a folder that holds an open file.
    """
    db_path = duet_data / "data" / "test.db"
    manager = DatabaseManager(db_path)
    manager.init()
    yield manager
    manager.close()


@pytest.fixture
def db_with_services(db: DatabaseManager) -> DatabaseManager:
    """Create DatabaseManager with initialized services (DI).

    Use this fixture when testing API endpoints that need services.
    """
    import time

    orientation_service = OrientationService(db)
    entities_service = EntitiesService(db)
    init_services(orientation_service, entities_service, time.time())
    yield db
    reset_services()


@pytest_asyncio.fixture
async def client(db_with_services: DatabaseManager) -> AsyncClient:
    """Create async HTTP test client.

    Uses ASGI transport for in-process testing (no network).
    """
    app = create_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.fixture
def entity_factory() -> type[EntityFactory]:
    """Return EntityFactory class for creating test entities.

    Usage in tests:
        def test_something(entity_factory, db):
            entity = entity_factory.workspace("MyWorkspace", "/path")
            db.insert_entity(entity)
    """
    return EntityFactory
