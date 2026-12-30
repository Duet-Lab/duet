"""Deploy, start, stop, and inspect the Duet backend.

The backend is a Python server that runs from `DuetData/backend/` with the
interpreter of `DuetData/.venv/`, on the port in the machine config. This module
is the one owner of its lifecycle: Duet Host, agents, and people all go through
the `duet backend` commands. A started server belongs to no caller and keeps
running until it is stopped.

Several commands may run at once (Host, agents in different chats), so every
action that changes the backend holds one lock per DuetData, from its first look
at the server to the check of the result. A server on the port is this
installation's only when it reports this DuetData; anything else is never
stopped or taken for ours.

Where things are comes from the pointer file `~/.org.ve68.duet` (or
`DUET_POINTER_FILE`) and `DuetConfig/<machine>.json`, which Duet Host writes when
Duet is set up. The backend reads both with its own code until it moves into
this package.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from duet import __version__, locks

POINTER_ENV = "DUET_POINTER_FILE"
POINTER_FILE = ".org.ve68.duet"
# Never copied into DuetData: development artifacts of a source tree.
EXCLUDED = (".venv", "__pycache__", ".pytest_cache", "node_modules", ".git")

# Windows refuses a connection to a closed localhost port only after about 2 s (it
# retries the SYN), so a shorter timeout reads a stopped backend as a hung one.
HEALTH_TIMEOUT_S = 5.0
# A cold Python start on a busy machine takes seconds; a crash ends the wait at once.
START_BUDGET_S = 15.0
STOP_BUDGET_S = 10.0
# How long a command waits for another one to finish with the same DuetData.
LOCK_BUDGET_S = 120.0
POLL_S = 0.2
LOG_TAIL_LINES = 30

Say = Callable[[str], None]


class BackendError(Exception):
    """A step failed. The message says what happened and what to do."""


class ForeignServer(BackendError):
    """The port is held by something that is not this installation's backend."""


@dataclass(frozen=True)
class Health:
    """What a running server of this installation says about itself."""

    version: str
    uptime_seconds: float
    pid: int | None


@dataclass(frozen=True)
class Place:
    """Where this computer keeps the backend."""

    data: Path
    port: int

    @property
    def backend(self) -> Path:
        return self.data / "backend"

    @property
    def venv(self) -> Path:
        return self.data / ".venv"

    @property
    def python(self) -> Path:
        if sys.platform == "win32":
            return self.venv / "Scripts" / "python.exe"
        return self.venv / "bin" / "python3"

    @property
    def log(self) -> Path:
        return self.data / "backend.log"

    @property
    def console(self) -> Path:
        """The server's own stdout and stderr: what it says before its log is set up."""
        return self.data / "backend-console.log"

    @property
    def version_file(self) -> Path:
        return self.backend / "VERSION"

    @property
    def locks(self) -> Path:
        return self.data / ".locks"

    @property
    def fresh(self) -> Path:
        """Where a deploy prepares the new tree, and where a failed one is set aside."""
        return self.data / "backend.new"

    @property
    def old(self) -> Path:
        """The previous tree while a deploy is under way."""
        return self.data / "backend.old"


def locate() -> Place:
    """Read the pointer and the machine config. Raises `BackendError` when Duet is not set up."""
    pointer_path = Path(os.environ.get(POINTER_ENV) or Path.home() / POINTER_FILE)
    pointer = _read_json(pointer_path, "the pointer file")
    fields = {key: pointer.get(key) for key in ("machine", "duetDataPath", "duetConfigPath")}
    missing = [key for key, value in fields.items() if not isinstance(value, str) or not value]
    if missing:
        raise BackendError(f"{pointer_path} lacks {', '.join(missing)}. Set Duet up again in Duet Host.")
    config_path = Path(fields["duetConfigPath"]) / f"{fields['machine']}.json"
    port = _read_json(config_path, "the machine config").get("port")
    if not isinstance(port, int) or isinstance(port, bool) or not 0 < port < 65536:
        raise BackendError(f"{config_path} has no valid `port`. Set Duet up again in Duet Host.")
    return Place(Path(fields["duetDataPath"]), port)


def default_source() -> Path:
    """`packages/backend` of the clone this command was installed from."""
    return Path(__file__).resolve().parents[2] / "packages" / "backend"


def installed_version(place: Place) -> str | None:
    return _read_version(place.backend)


def probe(place: Place) -> Health | None:
    """This installation's running server, or None when nothing listens on the port.

    Raises `BackendError` when the answer can't be trusted either way: the port
    doesn't answer in time, something other than a Duet backend answers, or the
    backend of another DuetData does.
    """
    try:
        data = _get(place, "/health")
    except _Refused:
        holder = _server_holder(place)
        # A server of this DuetData on this port that holds the lock but keeps the port
        # closed is starting or stopping: nothing answers yet, or any more.
        if holder and holder.get("port") not in (None, place.port):
            raise ForeignServer(
                f"The backend of {place.data} runs on port {holder.get('port')} (process {holder.get('pid')}), "
                f"not on the configured port {place.port}. Set the port back to stop it with "
                "`duet backend stop`, or end that process."
            )
        return None
    if not isinstance(data, dict) or data.get("status") != "ok":
        raise ForeignServer(f"Something other than the Duet backend answers on port {place.port}.")
    version, uptime, pid = data.get("version"), data.get("uptime_seconds"), data.get("pid")
    if not isinstance(version, str) or not isinstance(uptime, (int, float)):
        raise ForeignServer(f"Something other than the Duet backend answers on port {place.port}.")
    try:
        served = _get(place, "/duet-data-path")
    except _Refused:
        return None  # It stopped between the two requests.
    path = served.get("path") if isinstance(served, dict) else None
    if not isinstance(path, str) or not _same_folder(Path(path), place.data):
        raise ForeignServer(
            f"The backend on port {place.port} serves {path}, not {place.data}. "
            "Stop it from its own installation, or give this one another port."
        )
    return Health(version, uptime, pid if isinstance(pid, int) and not isinstance(pid, bool) else None)


def status(place: Place) -> dict:
    """Installed and running versions, and what they mean together."""
    installed, running = installed_version(place), probe(place)
    if running:
        state = "restart_needed" if installed and running.version != installed else "running"
    else:
        state = "stopped" if installed else "not_installed"
    return {
        "state": state,
        "installed": installed,
        "running": None if running is None else {
            "version": running.version,
            "uptime_seconds": running.uptime_seconds,
            "pid": running.pid,
        },
        "port": place.port,
        "duet_data": str(place.data),
    }


# Each action returns the status taken before it lets go of the lock: what it did,
# not what another command did right after.


def start(place: Place, say: Say) -> dict:
    """Start the installed backend unless it is running; succeeds only when a server answers."""
    with _exclusive(place):
        running = _settle(place)
        if running:
            say(f"The backend is already running (version {running.version}).")
            return status(place)
        _start(place, say)
        return _verified(place, installed_version(place))


def stop(place: Place, say: Say) -> dict:
    """Stop this installation's server, if it runs."""
    with _exclusive(place):
        _stop(place, say)
        return status(place)


def restart(place: Place, say: Say) -> dict:
    """Stop and start the installed backend; succeeds only when the installed version answers."""
    with _exclusive(place):
        _stop(place, say)
        _start(place, say)
        return _verified(place, installed_version(place))


def deploy(place: Place, source: Path, say: Say) -> dict:
    """Install the backend from `source` into DuetData and start it.

    The new tree is prepared beside the installed one before the server stops.
    Installing its packages, writing VERSION, starting it and checking that its
    version answers are one step with one way back: if any of it fails, the new
    tree is set aside and the previous one is put back and started. Only a
    checked result removes the previous tree. The shared `.venv` is not rolled
    back: packages a failed install added or upgraded stay.
    """
    source = source.resolve()
    if not (source / "server.py").is_file():
        raise BackendError(f"{source} is not a backend folder: it has no server.py.")
    with _exclusive(place):
        say(f"Source: {source}")
        _recover(place)
        previous = installed_version(place)
        version = _version(source, previous)
        say("Copying the backend...")
        _remove_tree(place.fresh)
        shutil.copytree(source, place.fresh, ignore=shutil.ignore_patterns(*EXCLUDED))
        # A production Host ships the package under backend/duet. A source
        # checkout (including --source in another worktree) has a sibling src/.
        package = source.parent.parent / "src" / "duet"
        if source.parent.name == "packages" and package.is_dir() and not (place.fresh / "duet").exists():
            shutil.copytree(package, place.fresh / "duet", ignore=shutil.ignore_patterns(*EXCLUDED))
        _make_writable(place.fresh)
        # A source may carry a VERSION of its own; the tree counts as installed only once its packages are.
        (place.fresh / "VERSION").unlink(missing_ok=True)
        was_running = _stop(place, say)
        if place.backend.exists():
            place.backend.rename(place.old)
        try:
            place.fresh.rename(place.backend)
        except OSError:
            if place.old.exists():
                place.old.rename(place.backend)
            raise
        try:
            _install_packages(place, say)
            place.version_file.write_text(version + "\n", encoding="utf-8")
            say(f"Installed version {version}.")
            _start(place, say)
            result = _verified(place, version)
        except (BackendError, OSError) as error:
            raise BackendError(_put_back(place, previous, was_running, say, error)) from error
        _remove_tree(place.old)
        return result


# --- steps, called under the lock ---


def _start(place: Place, say: Say) -> Health:
    running = _settle(place)
    if running:
        say(f"The backend is already running (version {running.version}).")
        return running
    server = place.backend / "server.py"
    if installed_version(place) is None or not server.is_file() or not place.python.is_file():
        raise BackendError(f"The backend is not installed in {place.data}. Run `duet backend deploy`.")
    say("Starting the backend...")
    # Not backend.log: the server rotates that file, and Windows can't rename a file held open.
    with open(place.console, "wb") as console:
        process = subprocess.Popen(
            [str(place.python), str(server)],
            cwd=place.backend,
            stdin=subprocess.DEVNULL,
            stdout=console,
            stderr=console,
            close_fds=True,
            **_detached(),
        )
    deadline = time.monotonic() + START_BUDGET_S
    while time.monotonic() < deadline:
        answer = _probe_while_changing(place)
        if answer:
            say(f"The backend is running (version {answer.version}).")
            return answer
        code = process.poll()
        if code is not None:
            raise BackendError(f"The backend exited while starting (code {code}).{_tail(place.console)}")
        time.sleep(POLL_S)
    process.kill()
    process.wait()
    reason = f"The backend did not answer within {START_BUDGET_S:.0f} s and was stopped."
    _log(place, "ERROR", reason)
    raise BackendError(reason + _tail(place.console))


def _stop(place: Place, say: Say) -> bool:
    running = _settle(place)
    if not running:
        say("The backend is not running.")
        return False
    say("Stopping the backend...")
    try:
        _post(place, "/stop")
    except _Refused:
        pass  # It was already going.
    deadline = time.monotonic() + STOP_BUDGET_S
    while time.monotonic() < deadline:
        if (_probe_while_changing(place) is None and _server_holder(place) is None
                and (running.pid is None or not _alive(running.pid))):
            if running.pid is None:
                # A server too old to report its process: closing the port is all it shows.
                time.sleep(2.0)
            say("The backend is stopped.")
            return True
        time.sleep(POLL_S)
    which = f"its process {running.pid}" if running.pid else "it"
    raise BackendError(
        f"The backend was asked to stop, but {which} is still running after {STOP_BUDGET_S:.0f} s. "
        "Nothing was changed; end the process and try again."
    )


def _probe_while_changing(place: Place) -> Health | None | bool:
    """`probe` while a server starts or stops: an answer cut off halfway is not yet a state.

    Returns the server, None when the port is closed, or False when the answer
    was ambiguous (a reset or a timeout) and the caller should look again.
    """
    try:
        return probe(place)
    except ForeignServer:
        raise  # No waiting makes another installation's server ours.
    except BackendError:
        return False


def _verified(place: Place, version: str | None) -> dict:
    """The status that ends a start: a server must answer, with `version` when one is given."""
    result = status(place)
    running = result["running"]
    if running is None:
        raise BackendError("The backend started, but no longer answers." + _tail(place.console))
    if version and running["version"] != version:
        raise BackendError(
            f"The backend answers with version {running['version']}, not the installed {version}. "
            "Run `duet backend restart`."
        )
    return result


def _settle(place: Place) -> Health | None:
    """This installation's server, or None once none runs, waiting out a start or a stop under way.

    A closed port with the server lock taken for this port is a server between its
    lock and its port: starting, or finishing a stop. It is neither running nor stopped.
    """
    deadline = time.monotonic() + STOP_BUDGET_S
    while True:
        running = _probe_while_changing(place)
        if running:
            return running
        holder = _server_holder(place) if running is None else {}
        if running is None and holder is None:
            return None
        if time.monotonic() >= deadline:
            who = f" (process {holder.get('pid')})" if holder else ""
            raise BackendError(
                f"A backend of {place.data}{who} holds it but doesn't answer on port {place.port}, "
                f"and hasn't finished starting or stopping in {STOP_BUDGET_S:.0f} s. Nothing was changed."
            )
        time.sleep(POLL_S)


def _install_packages(place: Place, say: Say) -> None:
    if not place.python.is_file():
        say("Creating the Python environment...")
        _run([sys.executable, "-m", "venv", str(place.venv)], "create the Python environment")
    requirements = place.backend / "requirements.txt"
    if requirements.is_file():
        say("Installing the backend's Python packages...")
        _run([str(place.python), "-m", "pip", "install", "--quiet", "--disable-pip-version-check",
              "--requirement", str(requirements)], "install the backend's Python packages")


def _put_back(place: Place, previous: str | None, was_running: bool, say: Say, error: Exception) -> str:
    """Set the new tree aside after a failed deploy and put the previous one back, running
    only if it was running before. Returns the story."""
    story = f"The new backend was not put into service: {error}"
    try:
        if _settle(place):
            _stop(place, say)
        if place.backend.exists():
            _remove_tree(place.fresh)
            place.backend.rename(place.fresh)  # Aside, whole: no half-deleted tree in the way.
        if place.old.exists():
            place.old.rename(place.backend)
    except (BackendError, OSError) as failure:
        return f"{story}\nThe previous version could not be put back ({failure}); it is in {place.old}."
    _remove_tree(place.fresh)
    if previous is None:
        return f"{story}\nNothing was installed before, so nothing is installed now."
    say(f"Put version {previous} back.")
    if not was_running:
        return f"{story}\nVersion {previous} is back in place and stopped, as it was."
    try:
        _start(place, say)
        _verified(place, previous)
    except BackendError as failure:
        return f"{story}\nVersion {previous} is back in place, but it did not start: {failure}"
    return f"{story}\nVersion {previous} is back in place and running."


def _recover(place: Place) -> None:
    """Undo what a deploy that stopped halfway left: the installed tree is the one with a VERSION."""
    if place.old.exists() and _read_version(place.old) and installed_version(place) is None:
        if place.backend.exists():
            _remove_tree(place.fresh)
            place.backend.rename(place.fresh)
        place.old.rename(place.backend)
    _remove_tree(place.old)
    _remove_tree(place.fresh)


def _make_writable(tree: Path) -> None:
    """A copied tree keeps its source's modes; DuetData's copy must be writable and removable."""
    for folder, _, files in os.walk(tree):
        os.chmod(folder, os.stat(folder).st_mode | 0o700)
        for name in files:
            path = os.path.join(folder, name)
            if not os.path.islink(path):
                os.chmod(path, os.stat(path).st_mode | 0o600)


def _remove_tree(tree: Path) -> None:
    if tree.exists():
        _make_writable(tree)
        shutil.rmtree(tree, ignore_errors=True)


# --- helpers ---


class _Refused(Exception):
    """Nothing listens on the port."""


def _get(place: Place, path: str) -> object:
    return _request(urllib.request.Request(f"http://127.0.0.1:{place.port}{path}"))


def _post(place: Place, path: str) -> object:
    return _request(urllib.request.Request(f"http://127.0.0.1:{place.port}{path}", method="POST"))


def _request(request: urllib.request.Request) -> object:
    """One request to the server. `_Refused` when nothing listens; `BackendError` when it can't be told."""
    try:
        with urllib.request.urlopen(request, timeout=HEALTH_TIMEOUT_S) as answer:
            body = answer.read()
    except urllib.error.HTTPError as error:
        error.close()
        raise BackendError(f"Port {request.full_url.split('/')[2]} answered {error.code} to {request.selector}.") from error
    except urllib.error.URLError as error:
        if isinstance(error.reason, ConnectionRefusedError):
            raise _Refused() from error
        raise BackendError(f"Can't tell whether the backend runs on {request.full_url}: {error.reason}") from error
    except ConnectionRefusedError as error:
        raise _Refused() from error
    except OSError as error:
        raise BackendError(f"Can't tell whether the backend runs on {request.full_url}: {error}") from error
    try:
        return json.loads(body)
    except ValueError:
        return None


@contextmanager
def _exclusive(place: Place) -> Iterator[None]:
    """One changing command per DuetData at a time, across processes."""
    place.locks.mkdir(parents=True, exist_ok=True)
    with open(place.locks / "backend.lock", "a+b") as handle:
        deadline = time.monotonic() + LOCK_BUDGET_S
        while not locks.try_lock(handle):
            if time.monotonic() >= deadline:
                raise BackendError(
                    f"Another `duet backend` command is still working with {place.data}. Try again when it finishes."
                )
            time.sleep(POLL_S)
        try:
            yield
        finally:
            locks.unlock(handle)


if sys.platform == "win32":
    def _alive(pid: int) -> bool:
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ctypes.get_last_error() == 5  # ERROR_ACCESS_DENIED: it exists
        try:
            code = ctypes.c_ulong()
            kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)

    def _detached() -> dict:
        """Popen options for a server that outlives the command and the app that ran it."""
        return {"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP}

else:
    def _alive(pid: int) -> bool:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        # A finished child of this process waits to be reaped; it is not running.
        try:
            reaped, _ = os.waitpid(pid, os.WNOHANG)
        except ChildProcessError:
            return True
        return reaped == 0

    def _detached() -> dict:
        """Popen options for a server that outlives the command and the app that ran it."""
        return {"start_new_session": True}


SERVER_LOCK_OFFSET = 1 << 20  # The byte `packages/backend/instance.py` locks, past the record.


def check_writer(data: Path) -> None:
    """Refuse to modify data alongside a server that uses only in-memory locks."""
    holder = _holder(data / ".locks" / "server.lock")
    if holder is not None and holder.get("lock_protocol") != 1:
        raise BackendError("Cannot write alongside an older or starting backend. "
                           "Check duet backend status. Stop or update the old server before writing.")


def _server_holder(place: Place) -> dict | None:
    return _holder(place.locks / "server.lock")


def _holder(path: Path) -> dict | None:
    """The record (`pid`, `port`) of whoever holds this DuetData's server lock
    (`packages/backend/instance.py`), or None when nobody does."""
    if not path.is_file():
        return None
    with open(path, "rb") as handle:
        # Another CLI probe briefly owns the same byte. Its file may still
        # describe a stopped, pre-locking server. Only trust a persistent
        # conflict, or the marker of a compatible server.
        for attempt in range(6):
            if attempt:
                time.sleep(0.01)
            if locks.try_lock(handle, SERVER_LOCK_OFFSET):
                locks.unlock(handle, SERVER_LOCK_OFFSET)
                return None
            handle.seek(0)
            try:
                record = json.loads(handle.read(4096))
            except ValueError:
                record = None
            if isinstance(record, dict) and record.get("lock_protocol") == 1:
                return record
    return record if isinstance(record, dict) else {}


def _read_json(path: Path, what: str) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise BackendError(f"Duet is not set up on this computer: {what} {path} is missing. Set it up in Duet Host.") from None
    except (OSError, ValueError) as error:
        raise BackendError(f"Can't read {what} {path}: {error}") from error
    if not isinstance(data, dict):
        raise BackendError(f"{what.capitalize()} {path} is not a JSON object.")
    return data


def _read_version(folder: Path) -> str | None:
    try:
        return (folder / "VERSION").read_text(encoding="utf-8").strip() or None
    except FileNotFoundError:
        return None


def _same_folder(a: Path, b: Path) -> bool:
    def norm(path: Path) -> str:
        return os.path.normcase(os.path.realpath(path))
    return norm(a) == norm(b)


def _run(command: list[str], what: str) -> None:
    result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip().splitlines()[-LOG_TAIL_LINES:]
        raise BackendError(f"Couldn't {what} (code {result.returncode}).\n" + "\n".join(detail))


def _version(source: Path, previous: str | None) -> str:
    """`<duet version>+<commit>[.dirty].<deploy time>`; no commit for a source outside Git.

    Taken under the lock, to the microsecond, and never the installed one: two
    deploys always install two versions that `status` can tell apart.
    """
    while True:
        stamp = datetime.now().strftime("%Y%m%d%H%M%S%f")
        if not previous or not previous.endswith(stamp):
            break
        time.sleep(0.001)
    parts = []
    commit = _git(source, "rev-parse", "--short", "HEAD")
    if commit:
        parts.append(commit)
        inputs = ["."] + (["../../src/duet"] if source.parent.name == "packages" else [])
        if _git(source, "status", "--porcelain", "--", *inputs):
            parts.append("dirty")
    return f"{__version__}+{'.'.join([*parts, stamp])}"


def _git(folder: Path, *args: str) -> str | None:
    try:
        result = subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def _tail(path: Path) -> str:
    """The last lines of a file, as context for an error."""
    try:
        lines = path.read_bytes().decode("utf-8", errors="replace").strip().splitlines()
    except OSError:
        return ""
    return (f"\n--- {path.name} ---\n" + "\n".join(lines[-LOG_TAIL_LINES:])) if lines else ""


def _log(place: Place, level: str, message: str) -> None:
    """Leave a line in backend.log: a process that was ended can't write its own."""
    try:
        with open(place.log, "a", encoding="utf-8") as log:
            log.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} [{level}] [duet] {message}\n")
    except OSError:
        pass
