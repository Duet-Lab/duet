"""A bundled server and the CLI on one disposable installation."""

import json
import os
import shutil
import socket
import subprocess
import sys
import time
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

from duet import locks
from duet.core.services.tickets.branches import ticket_lock
from tests.fixtures.filesystem import DuetDataBuilder, ManifestBuilder


def test_packaged_server_and_command_share_ticket_numbers(tmp_path):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    setup = DuetDataBuilder(tmp_path).with_port(port).add_root_workspace("Studio")
    data = setup.build()
    project = setup.get_root_workspace_path()
    ManifestBuilder.workspace(project, "Studio", ticket_code="ART")
    folder = data / "backend"
    source = Path(__file__).parents[1]
    for script in source.glob("*.py"):
        shutil.copy(script, folder)
    shutil.copytree(source.parents[1] / "src/duet", folder / "duet", ignore=shutil.ignore_patterns("__pycache__"))
    env = {**os.environ, "DUET_POINTER_FILE": str(setup.pointer_path), "PYTHONPATH": "",
           "HOME": str(tmp_path), "USERPROFILE": str(tmp_path)}

    def command(*args):
        result = subprocess.run([sys.executable, "-m", "duet", *args, "--json"], cwd=tmp_path,
                                env={**env, "PYTHONPATH": str(source.parents[1] / "src")},
                                timeout=30, capture_output=True)
        assert result.returncode == 0, (result.stdout, result.stderr)
        return json.loads(result.stdout)

    command("project", "scan")
    with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=10) as client:
        server = subprocess.Popen([sys.executable, str(folder / "server.py")], cwd=tmp_path, env=env)
        try:
            deadline = time.monotonic() + 20
            while True:
                assert server.poll() is None, "server exited during startup"
                try:
                    if client.get("/health").json()["pid"] == server.pid:
                        break
                except httpx.ConnectError:
                    pass
                assert time.monotonic() < deadline
                time.sleep(0.1)
            assert client.get("/projects").json() == command("project", "list")
            with ThreadPoolExecutor(2) as pool:
                with (data / ".locks/tickets.lock").open("a+b") as handle:
                    assert locks.try_lock(handle)
                    cli = pool.submit(command, "ticket", "create", "Ink", "--code", "ART")
                    http = pool.submit(client.post, "/tickets/new_ticket", json={"name": "Sky", "code": "ART"})
                    time.sleep(0.5)
                    assert client.get("/health").is_success
                    assert client.post("/tabs/new-intent", json={}).is_success
                    assert not cli.done() and not http.done()
                    assert not (project / "work").exists()
                numbers = [r["tickets"][0]["number"] for r in (cli.result(), http.result().json())]
            assert sorted(numbers) == ["ART001", "ART002"]
            for number in numbers:
                assert command("ticket", "show", number) == client.post("/tickets/tickets", json={"number": number}).json()
            assert command("shell", "tab", "list") == client.get("/tabs").json()
            assert client.post("/stop").is_success
            assert server.wait(timeout=10) == 0
        finally:
            if server.poll() is None:
                server.kill()
                server.wait()


def test_independent_tickets_can_do_git_work_in_parallel():
    entered = threading.Event()

    def other_ticket():
        with ticket_lock("ART002"):
            entered.set()

    with ThreadPoolExecutor(1) as pool:
        with ticket_lock("ART001"):
            job = pool.submit(other_ticket)
            assert entered.wait(3), "an unrelated Git operation is blocking this ticket"
        job.result()


def test_a_cli_probe_does_not_prevent_startup(tmp_path, monkeypatch):
    import instance

    original = instance._try_lock
    attempts = []

    def collide_once(handle):
        attempts.append(True)
        return len(attempts) > 1 and original(handle)

    monkeypatch.setattr(instance, "_try_lock", collide_once)
    monkeypatch.setattr(instance, "_held", None)
    instance.hold(tmp_path, 19680, file_locks=True)
    instance._held.close()
    assert len(attempts) == 2
