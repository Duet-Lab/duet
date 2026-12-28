"""`duet backend` against a real server process.

Each test sets up a DuetData of its own and deploys a small stand-in backend:
a stdlib server that finds its port the way the real one does, through the
pointer and the machine config, and answers `/health` and `/stop` by the same
contract. The command runs as a separate process, as a person or Duet Host runs it.
"""

from __future__ import annotations

import json
import os
import signal
import shutil
import socket
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from duet import __version__

SERVER = textwrap.dedent('''
    import json, os, socketserver, sys, threading, time
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from pathlib import Path

    pointer = json.loads(Path(os.environ["DUET_POINTER_FILE"]).read_text(encoding="utf-8"))
    config = Path(pointer["duetConfigPath"]) / (pointer["machine"] + ".json")
    port = json.loads(config.read_text(encoding="utf-8"))["port"]
    version = (Path(__file__).parent / "VERSION").read_text(encoding="utf-8").strip()
    data = pointer["duetDataPath"]
    started = time.time()
    BEHAVIOR = "{behavior}"
    if BEHAVIOR == "crash":
        print("the server can't start: broken on purpose", file=sys.stderr)
        sys.exit(3)

    # The lifetime lock of packages/backend/instance.py: one server per DuetData.
    locks = Path(data, ".locks")
    locks.mkdir(exist_ok=True)
    held = open(locks / "server.lock", "a+b")
    if sys.platform == "win32":
        import msvcrt
        held.seek(1 << 20)
        msvcrt.locking(held.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(held.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    held.seek(0)
    held.truncate()
    held.write(json.dumps({{"pid": os.getpid(), "port": port}}).encode())
    held.flush()
    if BEHAVIOR == "slow-open":
        time.sleep(1.5)  # The lock is taken, the port not open yet.

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path == "/duet-data-path":
                body = json.dumps({{"path": data}}).encode()

            else:
                body = json.dumps({{"status": "ok", "version": version,
                                   "uptime_seconds": time.time() - started, "pid": os.getpid()}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)
            if BEHAVIOR == "brief" and self.path == "/duet-data-path":
                # It has answered the start once; now it closes its port, so the next request
                # is refused, not cut off, and goes away.
                self.wfile.flush()
                self.server.socket.close()
                threading.Thread(target=server.shutdown).start()

        def do_POST(self):
            self.send_response(200)
            self.end_headers()
            if BEHAVIOR != "deaf":
                threading.Thread(target=server.shutdown).start()

    class Server(ThreadingHTTPServer):
        def server_bind(self):
            # HTTPServer looks up the host's name between bind and listen. A slow DNS on a
            # CI machine then keeps the port closed longer than a start may take.
            socketserver.TCPServer.server_bind(self)
            self.server_name, self.server_port = self.server_address[:2]

    server = Server(("127.0.0.1", port), Handler)
    server.serve_forever()
    server.server_close()
    if BEHAVIOR == "slow-exit":
        # The port is closed, but the process is still finishing.
        time.sleep(3)
        Path(data, "exited").write_text("late", encoding="utf-8")
''')


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def make_source(folder: Path, behavior: str = "normal") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "server.py").write_text(SERVER.format(behavior=behavior), encoding="utf-8")
    (folder / "requirements.txt").write_text("", encoding="utf-8")
    (folder / "__pycache__").mkdir(exist_ok=True)
    (folder / "__pycache__" / "junk.pyc").write_bytes(b"not copied")
    return folder


class Duet:
    """A computer with Duet set up: pointer, machine config, and an empty DuetData."""

    def __init__(self, root: Path, port: int | None = None):
        self.data, config = root / "DuetData", root / "DuetConfig"
        self.data.mkdir(parents=True)
        config.mkdir()
        self.port = port or free_port()
        (config / "test.json").write_text(json.dumps({"port": self.port}), encoding="utf-8")
        self.pointer = root / "pointer.json"
        self.pointer.write_text(json.dumps(
            {"machine": "test", "duetDataPath": str(self.data), "duetConfigPath": str(config)}), encoding="utf-8")

    def command(self, *args: str) -> list[str]:
        return [sys.executable, "-m", "duet", "backend", *args]

    @property
    def env(self) -> dict:
        return {**os.environ, "DUET_POINTER_FILE": str(self.pointer)}

    def run(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(self.command(*args), env=self.env, capture_output=True, text=True, timeout=180)

    def status(self) -> dict:
        result = self.run("status", "--json")
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)


@pytest.fixture
def duet(tmp_path: Path):
    computer = Duet(tmp_path)
    yield computer
    computer.run("stop")


@pytest.fixture(scope="session")
def venv_template(tmp_path_factory) -> Path:
    """One Python environment for the session: creating it is the slow part of a deploy."""
    venv = tmp_path_factory.mktemp("venv") / ".venv"
    subprocess.run([sys.executable, "-m", "venv", str(venv)], check=True)
    return venv


def give_venv(duet: Duet, venv_template: Path) -> None:
    shutil.copytree(venv_template, duet.data / ".venv", symlinks=True)


@pytest.fixture
def deployed(duet: Duet, tmp_path: Path, venv_template: Path) -> Duet:
    give_venv(duet, venv_template)
    result = duet.run("deploy", "--source", str(make_source(tmp_path / "source")), "--json")
    assert result.returncode == 0, result.stdout + result.stderr
    return duet


def test_nothing_installed(duet: Duet) -> None:
    assert duet.status() == {"state": "not_installed", "installed": None, "running": None,
                             "port": duet.port, "duet_data": str(duet.data)}
    result = duet.run("start")
    assert result.returncode == 1 and "duet backend deploy" in result.stderr


def test_deploy_installs_and_starts(deployed: Duet) -> None:
    status = deployed.status()
    assert status["state"] == "running"
    assert status["installed"] == status["running"]["version"]
    assert status["installed"].startswith(f"{__version__}+")
    assert (deployed.data / "backend" / "server.py").is_file()
    assert not (deployed.data / "backend" / "__pycache__").exists()


def test_the_server_outlives_the_command(deployed: Duet) -> None:
    # Every call above was a process of its own that has exited; the server still answers.
    time.sleep(0.5)
    assert deployed.status()["running"] is not None


def test_a_new_install_needs_a_restart(deployed: Duet) -> None:
    (deployed.data / "backend" / "VERSION").write_text("0.0.0+other\n", encoding="utf-8")
    assert deployed.status()["state"] == "restart_needed"
    result = deployed.run("restart", "--json")
    assert result.returncode == 0, result.stderr
    after = json.loads(result.stdout)
    assert after["state"] == "running" and after["running"]["version"] == "0.0.0+other"


def test_stop_and_start(deployed: Duet) -> None:
    assert deployed.run("stop").returncode == 0
    assert deployed.status()["state"] == "stopped"
    again = deployed.run("stop")
    assert again.returncode == 0 and "not running" in again.stderr
    assert deployed.run("start").returncode == 0
    pid = deployed.status()["running"]["pid"]
    twice = deployed.run("start")
    assert twice.returncode == 0 and "already running" in twice.stderr
    assert deployed.status()["running"]["pid"] == pid


def test_a_server_that_ignores_stop_is_an_error_not_a_kill(deployed: Duet, tmp_path: Path) -> None:
    result = deployed.run("deploy", "--source", str(make_source(tmp_path / "deaf", "deaf")))
    assert result.returncode == 0, result.stderr
    stopped = deployed.run("stop")
    assert stopped.returncode == 1 and "still running" in stopped.stderr
    assert deployed.status()["state"] == "running"
    os.kill(deployed.status()["running"]["pid"], signal.SIGTERM)  # Not left behind for the next test.


def test_stop_waits_for_the_process_not_the_port(deployed: Duet, tmp_path: Path) -> None:
    assert deployed.run("deploy", "--source", str(make_source(tmp_path / "slow", "slow-exit"))).returncode == 0
    assert deployed.run("stop").returncode == 0
    assert (deployed.data / "exited").read_text(encoding="utf-8") == "late"


def test_the_server_of_another_installation_is_not_ours(deployed: Duet, tmp_path: Path) -> None:
    other = Duet(tmp_path / "other", port=deployed.port)
    for action in ("status", "start", "stop"):
        result = other.run(action, "--json")
        assert result.returncode == 1, action
        assert str(deployed.data) in json.loads(result.stdout)["error"]
    assert deployed.status()["state"] == "running"


def test_two_deploys_at_once_take_turns(deployed: Duet, tmp_path: Path) -> None:
    sources = [make_source(tmp_path / name) for name in ("one", "two")]
    runs = [subprocess.Popen(deployed.command("deploy", "--source", str(source), "--json"), env=deployed.env,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for source in sources]
    results = [json.loads(run.communicate(timeout=180)[0]) for run in runs]
    assert [run.returncode for run in runs] == [0, 0], results
    assert all(result["state"] == "running" for result in results), results
    assert results[0]["installed"] != results[1]["installed"], "two deploys install two versions"
    final = deployed.status()
    assert final["state"] == "running" and final["installed"] == final["running"]["version"]
    assert final["installed"] in {result["installed"] for result in results}


def test_a_failed_install_puts_the_previous_version_back(deployed: Duet, tmp_path: Path) -> None:
    before = deployed.status()["installed"]
    broken = make_source(tmp_path / "broken")
    (broken / "requirements.txt").write_text("duet-no-such-package==0.0.0\n", encoding="utf-8")
    result = deployed.run("deploy", "--source", str(broken), "--json")
    assert result.returncode == 1
    error = json.loads(result.stdout)["error"]
    assert "install the backend's Python packages" in error and f"Version {before} is back in place and running" in error
    after = deployed.status()
    assert after["state"] == "running" and after["installed"] == before


def test_a_copy_error_keeps_the_json_contract(duet: Duet, tmp_path: Path) -> None:
    source = make_source(tmp_path / "dangling")
    (source / "gone").symlink_to(tmp_path / "missing")
    result = duet.run("deploy", "--source", str(source), "--json")
    assert result.returncode == 1 and json.loads(result.stdout)["error"]


def test_the_first_deploy_creates_the_python_environment(duet: Duet, tmp_path: Path) -> None:
    result = duet.run("deploy", "--source", str(make_source(tmp_path / "source")))
    assert result.returncode == 0, result.stderr
    assert "Creating the Python environment" in result.stderr
    assert duet.status()["state"] == "running"


def test_a_backend_that_does_not_start_is_an_error(duet: Duet, tmp_path: Path, venv_template: Path) -> None:
    give_venv(duet, venv_template)
    result = duet.run("deploy", "--source", str(make_source(tmp_path / "crash", "crash")), "--json")
    assert result.returncode == 1
    error = json.loads(result.stdout)["error"]
    assert "exited while starting" in error and "broken on purpose" in error
    # A deploy either puts its version into service or leaves things as they were: here, nothing installed.
    assert "nothing is installed now" in error
    assert duet.status()["state"] == "not_installed"


def test_a_folder_without_a_server_is_refused(duet: Duet, tmp_path: Path) -> None:
    (tmp_path / "empty").mkdir()
    result = duet.run("deploy", "--source", str(tmp_path / "empty"))
    assert result.returncode == 1 and "no server.py" in result.stderr
    assert not (duet.data / "backend").exists()


def test_without_setup_the_command_says_so(tmp_path: Path) -> None:
    env = {**os.environ, "DUET_POINTER_FILE": str(tmp_path / "missing.json")}
    result = subprocess.run([sys.executable, "-m", "duet", "backend", "status"], env=env,
                            capture_output=True, text=True)
    assert result.returncode == 1 and "not set up" in result.stderr


def test_a_server_that_takes_its_time_to_open_the_port_is_ours(duet: Duet, tmp_path: Path, venv_template: Path) -> None:
    give_venv(duet, venv_template)
    result = duet.run("deploy", "--source", str(make_source(tmp_path / "slow-open", "slow-open")), "--json")
    assert result.returncode == 0, result.stdout + result.stderr
    assert duet.status()["state"] == "running"


def test_one_installation_runs_one_server_even_on_two_ports(deployed: Duet) -> None:
    first = deployed.status()["running"]["pid"]
    config = next(deployed.pointer.parent.glob("DuetConfig/*.json"))
    other_port = free_port()
    config.write_text(json.dumps({"port": other_port}), encoding="utf-8")
    for action in ("status", "start", "deploy"):
        result = deployed.run(action, "--json")
        assert result.returncode == 1, action
        assert f"runs on port {deployed.port}" in json.loads(result.stdout)["error"], action
    config.write_text(json.dumps({"port": deployed.port}), encoding="utf-8")
    assert deployed.status()["running"]["pid"] == first, "the first server was left alone"


def test_a_failed_first_install_leaves_nothing_installed(duet: Duet, tmp_path: Path, venv_template: Path) -> None:
    give_venv(duet, venv_template)
    broken = make_source(tmp_path / "broken")
    (broken / "requirements.txt").write_text("duet-no-such-package==0.0.0\n", encoding="utf-8")
    result = duet.run("deploy", "--source", str(broken), "--json")
    assert result.returncode == 1 and "nothing is installed now" in json.loads(result.stdout)["error"]
    assert duet.status()["state"] == "not_installed"
    assert duet.run("start").returncode == 1


def test_a_server_that_answers_once_and_exits_is_not_a_deploy(deployed: Duet, tmp_path: Path) -> None:
    before = deployed.status()["installed"]
    result = deployed.run("deploy", "--source", str(make_source(tmp_path / "brief", "brief")), "--json")
    assert result.returncode == 1, result.stdout
    assert f"Version {before} is back in place and running" in json.loads(result.stdout)["error"]
    after = deployed.status()
    assert after["state"] == "running" and after["installed"] == before


def test_stop_in_the_middle_of_a_stop_waits_for_the_process(deployed: Duet, tmp_path: Path) -> None:
    assert deployed.run("deploy", "--source", str(make_source(tmp_path / "slow", "slow-exit"))).returncode == 0
    import urllib.request
    urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{deployed.port}/stop", method="POST")).close()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:  # Until the port is closed and the process is still finishing.
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{deployed.port}/health", timeout=0.5).close()
        except OSError:
            break
        time.sleep(0.05)
    assert deployed.run("stop").returncode == 0
    assert (deployed.data / "exited").read_text(encoding="utf-8") == "late"


REFUSE_VERSION = textwrap.dedent("""
    import sys
    from pathlib import Path
    real = Path.write_text

    def refuse(self, *args, **kwargs):
        if self.name == "VERSION" and self.parent.name == "backend":
            raise OSError("disk full")
        return real(self, *args, **kwargs)

    Path.write_text = refuse
    from duet.cli import main
    raise SystemExit(main(sys.argv[1:]))
""")


def test_a_version_that_cannot_be_written_puts_the_previous_one_back(deployed: Duet, tmp_path: Path) -> None:
    before = deployed.status()["installed"]
    result = subprocess.run(
        [sys.executable, "-c", REFUSE_VERSION, "backend", "deploy", "--source", str(make_source(tmp_path / "next")), "--json"],
        env=deployed.env, capture_output=True, text=True, timeout=180)
    assert result.returncode == 1, result.stdout + result.stderr
    error = json.loads(result.stdout)["error"]
    assert "disk full" in error and f"Version {before} is back in place and running" in error
    after = deployed.status()
    assert after["state"] == "running" and after["installed"] == before
    assert not (deployed.data / "backend.new").exists() and not (deployed.data / "backend.old").exists()


def test_a_failed_deploy_leaves_a_stopped_backend_stopped(deployed: Duet, tmp_path: Path) -> None:
    before = deployed.status()["installed"]
    assert deployed.run("stop").returncode == 0
    result = deployed.run("deploy", "--source", str(make_source(tmp_path / "crash", "crash")), "--json")
    assert result.returncode == 1
    assert f"Version {before} is back in place and stopped, as it was" in json.loads(result.stdout)["error"]
    after = deployed.status()
    assert after["state"] == "stopped" and after["installed"] == before and after["running"] is None


def test_a_deploy_starts_the_new_version_even_from_stopped(deployed: Duet, tmp_path: Path) -> None:
    assert deployed.run("stop").returncode == 0
    result = deployed.run("deploy", "--source", str(make_source(tmp_path / "next")), "--json")
    assert result.returncode == 0, result.stdout
    assert json.loads(result.stdout)["state"] == "running"
