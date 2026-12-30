"""Duet Backend HTTP Server.

HTTP server with REST API and MCP endpoint.
Entry point for the Python backend.

New architecture:
- Backend reads pointer file (~/.org.ve68.duet) to find DuetData and DuetConfig
- No more --data-path argument needed
- For testing: set env DUET_POINTER_FILE to override pointer path

Usage:
    python server.py
"""

import argparse
import asyncio
import faulthandler
import functools
import json
import logging
import os
import signal
import sys
import time
from collections.abc import Callable
from contextlib import asynccontextmanager
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.parse import urlsplit

import anyio
import uvicorn
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.types import ASGIApp, Receive, Scope, Send
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Mount, Route

import instance
from config import (
    ConfigError,
    get_db_path,
    get_duet_data_path,
    get_log_path,
    get_port,
    get_root_workspace_folders,
    get_version,
    running_version,
)
from services import navigator
from services.agent_templates import AgentDeployError
from services.navigator import UnknownProject
from db import DatabaseManager
from watcher import ManifestWatcher
from mcp_handler import (
    get_duet_data_path_str,
    get_entities_service,
    get_orientation_service,
    get_tabs_service,
    init_services,
    mcp,
    set_scan_runner,
)
from services.entities import EntitiesService
from services.tickets import ACTIONS as TICKET_ACTIONS, TicketError
from services.tabs.store import TabError
from services.tickets.model import TicketStorageError, parse_number
from services.orientation import OrientationService


# Logger
logger = logging.getLogger("duet")

# Server start time for uptime calculation
_start_time: float = 0

# Shutdown event
_shutdown_event: asyncio.Event | None = None

# Manifest watcher (initialized in lifespan)
_watcher: ManifestWatcher | None = None

# Initial scan background task (kept for cancellation on shutdown)
_initial_scan_task: asyncio.Task | None = None

# Timeout for uvicorn graceful shutdown (seconds).
# Host waits STOP_GRACE_PERIOD_MS (2s) = this timeout + 1s margin.
# See: packages/host/src/core/backend.ts → STOP_GRACE_PERIOD_MS
SHUTDOWN_TIMEOUT_S = 1.0

# Keeps the faulthandler target file alive (faulthandler requires the file
# object to stay open for the lifetime of the process).
_crash_log_file = None


def setup_logging() -> None:
    """Setup logging to file with rotation.

    Logs to DuetData/backend.log with:
    - Max size: 5 MB
    - Backup count: 1 (keeps backend.log.1)
    - Format: timestamp [level] message
    """
    log_path = get_log_path()
    log_path.parent.mkdir(parents=True, exist_ok=True)

    # Configure root logger
    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)

    # File handler with rotation
    file_handler = RotatingFileHandler(
        log_path,
        maxBytes=5 * 1024 * 1024,  # 5 MB
        backupCount=1,
        encoding="utf-8",
    )
    file_handler.setLevel(logging.INFO)

    # Format: 2025-01-31 14:30:52 [INFO] message
    formatter = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    file_handler.setFormatter(formatter)

    root_logger.addHandler(file_handler)

    # Also configure uvicorn loggers to use our handler
    # Set propagate=False to avoid duplicate logs through root logger
    for name in ["uvicorn", "uvicorn.error", "uvicorn.access"]:
        uv_logger = logging.getLogger(name)
        uv_logger.handlers = []
        uv_logger.addHandler(file_handler)
        uv_logger.propagate = False


# === REST API Handlers ===


async def health_handler(request: Request) -> JSONResponse:
    """GET /health - the version this server started with, its uptime, and its process.

    The version is the one installed when the app was created (`running_version`), not
    the file's current text: a deploy that replaced the files doesn't change what runs.
    """
    uptime = int(time.time() - _start_time) if _start_time else 0
    return JSONResponse(
        {
            "status": "ok",
            "version": running_version(),
            "uptime_seconds": uptime,
            "pid": os.getpid(),
        }
    )


async def stop_handler(request: Request) -> JSONResponse:
    """POST /stop - Graceful shutdown."""
    if _shutdown_event:
        _shutdown_event.set()
    return JSONResponse({"status": "stopping"})


async def duet_data_path_handler(request: Request) -> JSONResponse:
    """GET /duet-data-path - Path to DuetData."""
    return JSONResponse({"path": get_duet_data_path_str()})


async def projects_handler(request: Request) -> JSONResponse:
    """GET /projects - Get all registered projects."""
    projects = await asyncio.to_thread(get_entities_service().publish_projects)
    return JSONResponse({"projects": projects})


async def workspaces_handler(request: Request) -> JSONResponse:
    """GET /workspaces - Compatibility endpoint returning registered projects."""
    workspaces = await asyncio.to_thread(get_entities_service().publish_workspaces)
    return JSONResponse({"workspaces": workspaces})


async def agents_handler(request: Request) -> JSONResponse:
    """GET /agents - Discover instruction-bundle agents, offered in ?ticket=DUE118 or in a new ticket of ?project=DuetLab."""
    ticket_param = request.query_params.get("ticket")
    project = request.query_params.get("project")
    if project is not None and ticket_param is not None:
        return JSONResponse({"error": "pass only one of 'ticket' and 'project'", "code": "BAD_REQUEST"}, status_code=400)
    ticket: str | None = None
    if ticket_param is not None:
        try:
            ticket = parse_number(ticket_param)
        except (TicketError, AttributeError):
            return JSONResponse(
                {"error": "'ticket' must be a ticket number", "code": "BAD_REQUEST"},
                status_code=400,
            )
    try:
        agents = await anyio.to_thread.run_sync(get_orientation_service().list_agents, ticket, project)
    except TicketStorageError as error:
        return JSONResponse({"error": str(error), "code": "UNAVAILABLE"}, status_code=503)
    except UnknownProject as error:
        return JSONResponse({"error": str(error), "code": "NOT_FOUND"}, status_code=404)
    except TicketError as error:
        return JSONResponse({"error": str(error), "code": "REFUSED"}, status_code=409)
    except AgentDeployError as error:
        return JSONResponse({"error": str(error), "code": error.code}, status_code=error.status)
    return JSONResponse({"agents": agents})


async def run_scan_with_cache() -> dict:
    """Run scan (in a worker thread) and update the watcher.

    Shared by scan_handler (HTTP), ManifestWatcher (auto-rescan) and the
    initial scan at startup. The worker thread keeps the HTTP server (and
    /health) responsive during slow walks of CloudStorage mounts; the scan
    itself serializes with every other scan and writes the JSON cache
    (`EntitiesService.run_scan`). Returns scan result dict with duration_ms.
    """
    result = await asyncio.to_thread(get_entities_service().run_scan)

    # Restart watcher if root workspace folders changed (loop-only API —
    # must not run inside the worker thread)
    # The one place that starts the watcher and keeps it on the current roots:
    # after every scan, a skipped call included, because a scan of new roots may
    # have completed through another path and the watcher must follow the
    # settings either way. maybe_restart starts a watcher that is not running.
    if _watcher:
        try:
            _watcher.maybe_restart(get_root_workspace_folders())
        except Exception as e:
            logger.warning(f"Failed to update watcher: {e}")

    return result


async def scan_handler(request: Request) -> JSONResponse:
    """POST /scan - Rescan hierarchy."""
    return JSONResponse(await run_scan_with_cache())


async def deploy_instructions_handler(request: Request) -> JSONResponse:
    """POST /deploy-instructions - Deploy a workspace's instruction components.

    Request body: {"workspace_path": "/path"}: a workspace folder itself,
    absolute or as an alpha path. Legacy declarations or a compiled agent
    are installed into its Drive folder, and an agent also into its folders in the
    tabs on the bar. With the optional "ticket", the number of a tab, an agent goes
    only into its folder in that tab, created if needed, and the response has its
    "path". Agent errors return 422 (build) or 500 (install).

    Response: {status, mode, notes, deployed: {...}, warnings: [...], errors: [...]}; `errors`
    lists the symlinks in the workspace folder that the deploy refused to follow.
    """
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(
            {"error": "Invalid JSON body", "code": "BAD_REQUEST"},
            status_code=400,
        )

    target = None
    for key in ("agent", "target", "project_path", "workspace_path"):
        if key in body:
            target = body.get(key)
            break
    if not isinstance(target, str) or not target.strip():
        return JSONResponse(
            {"error": "'target' (or 'agent' / 'project_path') must be a non-empty string", "code": "BAD_REQUEST"},
            status_code=400,
        )

    if "focus_tab" in body:
        # An old plugin would start the thread in a folder that gets no instructions.
        return JSONResponse(
            {"error": "'focus_tab' is no longer supported. Update the Duet Shell plugin, "
                      "which sends 'ticket' and starts threads in the returned 'path'",
             "code": "BAD_REQUEST"},
            status_code=400,
        )
    ticket = body.get("ticket")
    if ticket is not None:
        try:
            ticket = parse_number(ticket)
        except (TicketError, AttributeError):
            return JSONResponse(
                {"error": "'ticket' must be a ticket number", "code": "BAD_REQUEST"},
                status_code=400,
            )

    try:
        # Off the event loop: a deploy reads cloud drives and may wait for another one.
        result = await anyio.to_thread.run_sync(
            get_orientation_service().deploy_instructions, target, ticket)
    except AgentDeployError as e:
        return JSONResponse({"error": str(e), "code": e.code}, status_code=e.status)
    except ConfigError as e:
        return JSONResponse(
            {"error": str(e), "code": "CONFIG_ERROR"},
            status_code=422,
        )
    return JSONResponse(result)


async def tickets_handler(request: Request) -> JSONResponse:
    """POST /tickets/{action} - Run a ticket operation.

    `action` is `tickets`, `new_ticket`, `move_ticket`, `edit_ticket`, or
    `add_worktree`; the body is a JSON object with the operation's arguments.
    This is the same code the MCP tools of those names run (`services/tickets`),
    so the Extension and agents get identical behavior.

    Response: `{text, is_error, tickets}`. `text` is Markdown; a failed
    operation has `is_error: true` and a text starting with `Error:`.
    `tickets` lists the tickets the operation looked up, created, moved, or
    edited as `{number, name, shelf, folder, owner, additional_workspaces, branch,
    worktrees, parked}`, so a client never has to parse the text. HTTP 400 is only for a request that isn't a JSON object, 404
    for an unknown action.
    """
    action = request.path_params["action"]
    if action not in TICKET_ACTIONS:
        return JSONResponse(
            {"error": f"Unknown ticket action '{action}'", "code": "NOT_FOUND"},
            status_code=404,
        )
    try:
        arguments = await request.json()
    except Exception:
        arguments = None
    if not isinstance(arguments, dict):
        return JSONResponse(
            {"error": "Body must be a JSON object of arguments", "code": "BAD_REQUEST"},
            status_code=400,
        )
    # Off the event loop: ticket folders live on a cloud drive that can stall.
    work = functools.partial(get_orientation_service().ticket_action, action, **arguments)
    result = await anyio.to_thread.run_sync(work)
    return JSONResponse(
        {"text": result.text, "is_error": result.is_error, "tickets": result.tickets})


# === Focus tabs, for the shell on this machine ===

_LOOPBACK = ("127.0.0.1", "::1", "localhost")


def _not_local(request: Request) -> str | None:
    """Why a request doesn't come from a program on this machine, or None if it does.

    A page in a browser here also reaches this port. It always sends its origin,
    and a page that points its own domain at 127.0.0.1 sends that domain as the host.
    """
    if request.client is None or request.client.host not in _LOOPBACK:
        return "only this machine can use it"
    if request.url.hostname not in _LOOPBACK:
        return "unexpected Host header"
    origin = request.headers.get("origin")
    if origin is not None and urlsplit(origin).netloc != request.url.netloc:
        return "web pages can't use it"
    return None


def _local_json(work: Callable[..., dict], required: tuple[str, ...] = (), optional: tuple[str, ...] = (),
                threads: int | None = None):
    """A handler that takes JSON from this machine and passes its fields to `work`, in a worker thread.

    `threads` gives the route worker threads of its own. The shared ones can all
    be waiting for a stalled drive, and moving a tab must not wait with them;
    nor may a poll of the tabs take all the shared ones.

    Refusals are `{error, code}`: 403 for a caller from elsewhere, 400 for a
    malformed body, 409 when the request can't be carried out, 503 when the
    ticket folders can't be read in time.
    """
    limiter = anyio.CapacityLimiter(threads) if threads else None

    async def handler(request: Request) -> JSONResponse:
        def refuse(status: int, code: str, error: object) -> JSONResponse:
            return JSONResponse({"error": str(error), "code": code}, status_code=status)

        if reason := _not_local(request):
            return refuse(403, "FORBIDDEN", f"{request.url.path}: {reason}")
        body = {}
        if request.method == "POST":
            if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
                return refuse(400, "BAD_REQUEST", "Content-Type must be application/json")
            try:
                body = await request.json()
            except ValueError:
                body = None
            if not isinstance(body, dict):
                return refuse(400, "BAD_REQUEST", "Body must be a JSON object")
            missing = [name for name in required if name not in body]
            unknown = [name for name in body if name not in (*required, *optional)]
            if missing or unknown:
                return refuse(400, "BAD_REQUEST", f"missing {missing[0]!r}" if missing else f"unknown {unknown[0]!r}")
        try:
            answer = await anyio.to_thread.run_sync(functools.partial(work, **body), limiter=limiter)
            # ASCII with escapes: half of a surrogate pair in one hand-edited file must not
            # break the answer about all the others.
            return Response(json.dumps(answer), media_type="application/json")
        except TicketStorageError as error:
            return refuse(503, "UNAVAILABLE", error)
        except (TabError, TicketError) as error:
            return refuse(409, "REFUSED", error)
    return handler


def _text(value: object) -> str:
    if not isinstance(value, str):
        raise TabError("expected text")
    return value


def _tab_routes() -> list[Route]:
    """Routes for the shell's plugin. They are not MCP tools: agents work with tickets, not tabs."""
    def list_tabs() -> dict:
        return get_tabs_service().tabs()

    def new_intent() -> dict:
        return get_tabs_service().new_intent()

    def create(ticket, sectionId, instead=None) -> dict:
        return get_tabs_service().create(ticket, sectionId, instead)

    def place(**fields) -> dict:
        return get_tabs_service().place(**fields)

    def save_page(ticket, page) -> dict:
        return get_tabs_service().save_page(ticket, page)

    def open_page(ticket, page) -> dict:
        return get_tabs_service().open_page(ticket, page)

    def close_page(ticket, page) -> dict:
        return get_tabs_service().close_page(ticket, page)

    def update_page(ticket, page) -> dict:
        return get_tabs_service().update_page(ticket, page)

    def search_results(ticket, search, text) -> dict:
        return get_tabs_service().save_search_results(ticket, search, text)

    def folders(ticket) -> dict:
        return get_orientation_service().focus_folders(_text(ticket))

    def resolve(addresses) -> dict:
        if not isinstance(addresses, list) or not all(isinstance(item, str) for item in addresses):
            raise TabError("`addresses` must be a list of alpha paths")
        return {"paths": get_orientation_service().locate_paths(addresses)}

    def board(project=None, workspace=None) -> dict:
        if (project is None) == (workspace is None):
            raise TabError("pass `project` (or `workspace`)")
        chosen = _text(project if project is not None else workspace)
        return navigator.board(get_orientation_service().ticket_env(), chosen)

    def assign_code(project=None, workspace=None, own="", inherit="") -> dict:
        if (project is None) == (workspace is None):
            raise TabError("pass `project` (or `workspace`)")
        chosen = _text(project if project is not None else workspace)
        return navigator.assign_code(get_orientation_service().ticket_env, get_entities_service(),
                                     chosen, _text(own), _text(inherit))

    def open_ticket(**fields) -> dict:
        return get_tabs_service().open_ticket(**fields)

    return [
        Route("/navigator/board", _local_json(board, (), ("project", "workspace")), methods=["POST"]),
        Route("/navigator/assign-code", _local_json(assign_code, (), ("project", "workspace", "own", "inherit")),
              methods=["POST"]),
        Route("/navigator/open", _local_json(open_ticket, (), ("existing", "project", "workspace", "new", "home", "instead")),
              methods=["POST"]),
        Route("/tabs", _local_json(list_tabs, threads=4), methods=["GET"]),
        Route("/tabs/new-intent", _local_json(new_intent, threads=4), methods=["POST"]),
        Route("/tabs/create", _local_json(create, ("ticket", "sectionId"), ("instead",)), methods=["POST"]),
        Route("/tabs/place", _local_json(place, ("tab", "to"), ("before",), threads=4), methods=["POST"]),
        Route("/tabs/save-page", _local_json(save_page, ("ticket", "page"), threads=4), methods=["POST"]),
        # These read and write on drives that may stall, so they share no threads with the routes above.
        Route("/tabs/open-page", _local_json(open_page, ("ticket", "page"), threads=2), methods=["POST"]),
        Route("/tabs/close-page", _local_json(close_page, ("ticket", "page"), threads=2), methods=["POST"]),
        Route("/tabs/update-page", _local_json(update_page, ("ticket", "page"), threads=2), methods=["POST"]),
        Route("/tabs/search-results", _local_json(search_results, ("ticket", "search", "text"), threads=2), methods=["POST"]),
        Route("/focus/folders", _local_json(folders, ("ticket",), threads=2), methods=["POST"]),
        Route("/paths/resolve", _local_json(resolve, ("addresses",), threads=4), methods=["POST"]),
    ]


# === Application Setup ===


async def _initial_scan_and_watch() -> None:
    """Initial scan in a worker thread; the shared scan path starts the watcher.

    Runs as a background task after the server starts listening: the scan
    walks all root workspace folders (CloudStorage mounts — seconds on a cold
    cache) and must never block /health, or `duet backend start` gives up on the
    server and ends it. Every outcome — success with timing, or failure with full
    traceback — is logged so a dead scan is always diagnosable.
    """
    try:
        folders = get_root_workspace_folders()
        if not folders:
            logger.info("No root workspace folders configured, skipping initial scan")
            return
        logger.info("Running initial scan")
        result = await run_scan_with_cache()
        logger.info(
            "Initial scan %s: %s entities in %s ms",
            result.get("status"),
            result.get("entities_count", 0),
            result.get("duration_ms", "?"),
        )
        # run_scan_with_cache has started the watcher on the roots read after the
        # scan; starting it here on `folders`, read before, would undo a change
        # of roots made during the scan.
    except asyncio.CancelledError:
        logger.info("Initial scan cancelled (shutdown)")
        raise
    except Exception:
        logger.exception("Initial scan/watcher failed")


@asynccontextmanager
async def lifespan(app: Starlette):
    """Application lifespan handler."""
    global _start_time

    _start_time = time.time()
    # Note: _shutdown_event is created in run_server() before app starts

    # Initialize database
    db = DatabaseManager()
    db.init()

    # Initialize services with DI
    orientation_service = OrientationService(db)
    entities_service = EntitiesService(db, cache_dir=get_duet_data_path() / "data")

    # Initialize services (shared between REST and MCP handlers)
    init_services(orientation_service, entities_service, _start_time)
    set_scan_runner(run_scan_with_cache)

    logger.info(f"Duet backend started (version {running_version()})")

    # Setup signal handlers for graceful shutdown
    # add_signal_handler is Unix-only; `duet backend stop` uses POST /stop everywhere
    if sys.platform != 'win32':
        loop = asyncio.get_event_loop()

        def handle_signal():
            if _shutdown_event:
                _shutdown_event.set()

        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, handle_signal)

    # Initial scan + manifest watcher — run as a background task, NOT inline.
    # Inline scan delays uvicorn's listen socket: `duet backend start` polls
    # /health with a short budget and ends the process if it doesn't answer in
    # time. See _initial_scan_and_watch.
    global _watcher, _initial_scan_task
    _watcher = ManifestWatcher(
        on_scan=run_scan_with_cache,
        frontmatters=lambda: entities_service.index_frontmatters,
    )
    _initial_scan_task = asyncio.create_task(_initial_scan_and_watch())

    # Initialize MCP session manager (required for streamable HTTP transport)
    async with mcp.session_manager.run():
        try:
            yield
        finally:
            # Cleanup
            if _initial_scan_task and not _initial_scan_task.done():
                _initial_scan_task.cancel()
            _initial_scan_task = None
            _watcher.stop()
            _watcher = None
            db.close()
            logger.info("Duet backend stopped")


class MCPPathMiddleware:
    """Route slashless MCP requests to the mount without redirecting the client."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["path"] == "/mcp":
            scope = {**scope, "path": "/mcp/", "raw_path": b"/mcp/"}
        await self.app(scope, receive, send)


def create_app() -> Starlette:
    """Create Starlette application."""
    # Create MCP app first to initialize session_manager (used in lifespan)
    mcp_app = mcp.streamable_http_app()

    routes = [
        Route("/health", health_handler, methods=["GET"]),
        Route("/stop", stop_handler, methods=["POST"]),
        Route("/duet-data-path", duet_data_path_handler, methods=["GET"]),
        Route("/projects", projects_handler, methods=["GET"]),
        Route("/workspaces", workspaces_handler, methods=["GET"]),
        Route("/agents", agents_handler, methods=["GET"]),
        Route("/scan", scan_handler, methods=["POST"]),
        Route("/deploy-instructions", deploy_instructions_handler, methods=["POST"]),
        Route("/tickets/{action}", tickets_handler, methods=["POST"]),
        *_tab_routes(),
        # Mount MCP at /mcp (streamable HTTP transport)
        Mount("/mcp", app=mcp_app),
    ]

    app = Starlette(
        routes=routes,
        middleware=[Middleware(MCPPathMiddleware)],
        lifespan=lifespan,
    )
    running_version()  # The snapshot is taken now, when the app the process runs is created.
    return app


async def run_server(port: int, host: str = "127.0.0.1") -> None:
    """Run the server with shutdown support."""
    global _shutdown_event

    # Create shutdown event BEFORE starting server (fixes race condition)
    _shutdown_event = asyncio.Event()

    uconfig = uvicorn.Config(
        create_app(),
        host=host,
        port=port,
        log_config=None,  # Use our logging setup instead of uvicorn's default
    )
    server = uvicorn.Server(uconfig)

    # Run server in background task
    server_task = asyncio.create_task(server.serve())

    # Wait for shutdown signal
    await _shutdown_event.wait()

    # Graceful shutdown: tell uvicorn to exit, then wait with timeout.
    #
    # `duet backend stop` asks with /stop and waits for the process to exit;
    # it never ends the process itself. Without the timeout, open MCP/SSE
    # connections would keep uvicorn alive forever after /stop, so the 1 s
    # timeout + cancel() is what makes /stop end the process.
    server.should_exit = True
    try:
        await asyncio.wait_for(server_task, timeout=SHUTDOWN_TIMEOUT_S)
    except asyncio.TimeoutError:
        logger.warning("Server shutdown timed out, forcing exit")
        server_task.cancel()
        try:
            await server_task
        except asyncio.CancelledError:
            pass


def main() -> None:
    """Main entry point.

    Backend reads pointer file (~/.org.ve68.duet) to find configuration.
    No arguments needed (except optional --help).
    """
    parser = argparse.ArgumentParser(description="Duet Backend Server")
    # No required arguments - backend reads pointer file
    parser.parse_args()

    # Setup logging to file
    # Note: This may fail if pointer is missing, but we want fast fail anyway
    try:
        setup_logging()
    except Exception as e:
        print(f"Failed to setup logging: {e}", file=sys.stderr)
        sys.exit(1)

    # Native-crash safety net: segfaults / fatal signals dump Python
    # tracebacks here (backend.log can't capture them — the interpreter is
    # already dying). SIGKILL still leaves no trace; Host logs that case.
    global _crash_log_file
    try:
        crash_path = get_log_path().with_name("backend-crash.log")
        _crash_log_file = open(crash_path, "a", encoding="utf-8")
        faulthandler.enable(file=_crash_log_file)
    except Exception as e:
        logger.warning(f"Failed to enable faulthandler: {e}")

    # Validate configuration before starting (fail fast)
    try:
        from config import get_duet_data_path, ConfigError

        duet_data = get_duet_data_path()
        get_version()
        get_port()
        get_root_workspace_folders()
    except ConfigError as e:
        logger.error(f"Config error: {e}")
        logger.error(
            "Run Duet Host to create pointer file and configuration."
        )
        sys.exit(1)

    # Read port from config (validated above)
    port = get_port()

    # One backend per DuetData: a second one, on another port, stops here.
    try:
        instance.hold(duet_data, port)
    except instance.AlreadyRunning as e:
        logger.error(f"Not starting: {e}")
        print(f"Not starting: {e}", file=sys.stderr)
        sys.exit(1)

    logger.info(f"Starting Duet backend on 127.0.0.1:{port}")
    logger.info(f"DuetData path: {duet_data}")

    # Ensure database directory exists
    get_db_path().parent.mkdir(parents=True, exist_ok=True)

    # Run server (will fail with error if port is busy)
    try:
        asyncio.run(run_server(port, "127.0.0.1"))
    except Exception:
        # Last-resort: any fatal error must reach the log, not just stderr
        logger.exception("Fatal error, backend exiting")
        sys.exit(1)


if __name__ == "__main__":
    main()
