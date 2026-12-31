"""Exercise the installed entry point in short-lived processes, outside the checkout."""

import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import yaml

from duet import backend, locks, usage
from duet.backend import SERVER_LOCK_OFFSET

CLI = [sys.executable, "-m", "duet"]


def call(*args, status=0, stdin=None, machine=True):
    result = subprocess.run(
        [*CLI, *args, *(["--json"] if machine else [])],
        cwd=Path.home(), capture_output=True, timeout=30,
        input=None if stdin is None else json.dumps(stdin, ensure_ascii=False).encode(),
    )
    assert result.returncode == status, (args, result.stdout, result.stderr)
    assert b"Traceback" not in result.stderr
    if machine:
        return json.loads(result.stdout.decode())
    if status:
        assert not result.stdout
        return result.stderr.decode()
    return result.stdout.decode()


@pytest.fixture
def profile(tmp_path, monkeypatch):
    project = tmp_path / "Studio"
    project.mkdir()
    (project / "context.json").write_text('{"version":4,"meta":true}', encoding="utf-8")
    (project / "INDEX.md").write_text(
        "---\nfolder-type: project\nname: Studio\nticket-code: ART\n---\n", encoding="utf-8")
    desk = project / "Paint"
    desk.mkdir()
    (desk / "context.json").write_text('{"version":4}', encoding="utf-8")
    (desk / "INDEX.md").write_text(
        "---\nfolder-type: project\nname: Paint\nticket-code: inherit\n---\n", encoding="utf-8")
    data = tmp_path / "Data"
    data.mkdir()
    # No port, backend, VERSION, or server environment.
    (tmp_path / "settings.json").write_text('{"root_workspace_folders":["@Studio"]}', encoding="utf-8")
    (tmp_path / "pc.json").write_text(json.dumps({"@Studio": str(project)}), encoding="utf-8")
    pointer = tmp_path / "pointer.json"
    pointer.write_text(json.dumps(dict(machine="pc", duetDataPath=str(data),
                                       duetConfigPath=str(tmp_path))), encoding="utf-8")
    monkeypatch.setenv("DUET_POINTER_FILE", str(pointer))
    return data


@pytest.fixture
def scanned(profile):
    assert call("project", "scan")["status"] == "completed"
    return profile


@pytest.fixture
def tab(scanned):
    record = call("ticket", "create", "Sky", "--project", "Studio")["tickets"][0]
    assert call("shell", "tab", "create", "--input", "-",
                stdin={"ticket": "ART001", "sectionId": "sec_example"})["created"]
    return Path(record["folder"])


def test_help_is_offline_and_examples_parse():
    from duet.commands import SHELL, TICKETS

    assert "duet ticket show" in call(machine=False)
    assert call("ticket", "move", "--help", machine=False) == call("help", "ticket", "move", machine=False)
    assert "duet ticket show" in call("ticket", "shwo", status=2)["error"]
    assert "repeating" in call("help", "ticket", "create", machine=False).lower()
    assert "duet shell tab new" in call("guide", "commands", machine=False)
    assert "Duet organizes work into registered projects and numbered tickets." in call("guide", "intro", machine=False)
    assert "## Meta-enterprise and project tree" in call("guide", "concepts", machine=False)
    assert "duet module load" in call("guide", "modules", machine=False)
    assert "duet orient" in call("guide", machine=False)
    assert "duet orient '@ART001'" in call("guide", "@ART001", status=2, machine=False)
    # `duet help module run ...` must print help and NEVER execute the script.
    run_help = call("help", "module", "run", "example:demo", "boom.py", machine=False)
    assert "usage: duet module run" in run_help
    assert set(usage.COMMANDS) == set(SHELL) | set(TICKETS) | {
        "agent list", "instructions deploy", "module list", "module load", "module run",
        "orient", "path resolve", "project list", "project scan",
        "shell data-path", "shell turn plan", "shell turn report",
    }
    for name in usage.COMMANDS:
        help_text = usage.parser_for(name).format_help()
        assert "Example:" in help_text and "JSON:" in help_text and "Exit:" in help_text


@pytest.mark.parametrize("args", [
    ["ticket", "create", "--code", "ART"],
    ["ticket", "create", "Sky", "--unnamed", "--code", "ART"],
    ["ticket", "create", "Sky", "--code", "ART", "--code=RED"],
    ["ticket", "create", "Sky", "--code", "ART", "--omit-additional", "--additional", "@Paint"],
    ["ticket", "create", "Sky", "--project", "Studio", "--ty", "task"],
    ["ticket", "edit", "ART001", "--clear", "icon", "--icon", "X"],
    ["ticket", "move", "ART001"],
    ["ticket", "move", "ART001", "--to", "archive", "--park", "A=branch"],
    ["ticket", "move", "ART001", "--to", "backlog", "--park", "A=branch", "--drop-parked", "A"],
    ["agent", "list", "--ticket", "ART001", "--project", "Studio"],
    ["orient", "--unknown-flag"],
    ["module", "load", "bad/path"],
    ["module", "run", "b:m"],
    ["shell", "page", "save", "--input", "-"],
])
def test_bad_syntax_before_setup(args):
    assert call(*args, status=2, stdin={"ticket": "ART001", "page": {}, "wait": False})["code"] == "BAD_REQUEST"


def test_registry_is_explicit(profile):
    db = profile / "data/entities.db"
    assert Path(call("shell", "data-path")["path"]).samefile(profile)
    assert "duet project scan" in call("project", "list", status=1)["error"]
    assert not db.exists()
    db.parent.mkdir(exist_ok=True)
    db.touch()
    assert "duet project scan" in call("orient", ".", status=1)["error"]
    assert db.stat().st_size == 0
    call("project", "scan")
    before = db.stat().st_mtime_ns
    assert [p["name"] for p in call("project", "list")["projects"]] == ["Studio", "Paint"]
    assert "Studio" in call("orient", "@Studio")["text"]
    assert db.stat().st_mtime_ns == before
    assert not (profile / "backend").exists()


def test_ticket_lifecycle_and_orientation(scanned, monkeypatch):
    monkeypatch.setenv("PYTHONIOENCODING", "ascii")
    output = call("ticket", "create", "Небо", "--code", "ART", "--icon", "🧪", machine=False)
    assert "ART001" in output and "Небо" in output and "🧪" in output
    card = call("ticket", "show", "ART001")
    assert not card["is_error"] and "Resolved 1" not in card["text"]
    folder = Path(card["tickets"][0]["folder"])
    assert "ART001" in call("orient", "@Studio", "--folder", str(folder))["text"]
    assert "ART001" in call("orient", "@Studio", "--ticket", "ART001")["text"]
    assert "ART001" in call("orient", ".", "--ticket", "ART001")["text"]
    assert "ART001" in call("orient", "@ART001")["text"]
    assert "ART001" in call("orient", "ART001")["text"]
    overview = call("ticket", "list", "--code", "ART", machine=False)
    assert "duet ticket show ART001" in overview and "tickets(" not in overview
    assert "tickets(" in call("ticket", "list", "--code", "ART")["text"]
    assert "ART001" in call("ticket", "show", "ART404", "ART001")["text"]
    assert call("ticket", "show", "ART404", status=1)["is_error"]
    assert "Error:" in call("ticket", "show", "ART404", machine=False, status=1)
    call("ticket", "prepare", "ART001")
    note = folder / "Notepad.md"
    note.write_text("Personal notes", encoding="utf-8")
    call("ticket", "prepare", "ART001")
    call("ticket", "edit", "ART001", "--name", "Sky", "--clear", "icon")
    moved = call("ticket", "move", "ART001", "--to", "archive")["tickets"][0]
    assert moved["shelf"] == "archive" and not folder.exists()
    paths = call("path", "resolve", "@ART001/Notepad.md", "@ART001/new/file.md", "@Nowhere", "@Nowhere")["paths"]
    assert Path(paths[0]["path"]).read_text(encoding="utf-8") == "Personal notes"
    assert paths[0]["ticket"]["state"] == "closed"
    assert not paths[1]["exists"] and paths[1]["nearest"]["address"] == "@ART001"
    assert paths[2]["error"]["code"] and paths[2] == paths[3]
    assert call("path", "resolve", "@Nowhere")["paths"][0]["error"]


def test_additional_projects_are_not_interchangeable(scanned):
    for options, expected in [([], ["@Paint"]), (["--no-additional"], []),
                              (["--omit-additional"], None), (["--additional", "@Paint"], ["@Paint"])]:
        result = call("ticket", "create", "--unnamed", "--project", "Paint", *options)
        assert result["tickets"][0]["additional_projects"] == expected
    for option, expected in [(["--no-additional"], []), (["--omit-additional"], None),
                             (["--additional", "@Paint"], ["@Paint"])]:
        assert call("ticket", "edit", "ART001", *option)["tickets"][0]["additional_projects"] == expected


def test_turns_and_utf8_stdin_without_profile(monkeypatch, tmp_path):
    monkeypatch.setenv("PYTHONIOENCODING", "cp1252")
    text = "### Ещё 🧪"
    assert call("shell", "turn", "report", "--input", "-", stdin={"report": text}) == {"text": text}
    plan = tmp_path / "plan.json"
    plan.write_text('{"items":["First"],"fmt":"plain"}', encoding="utf-8")
    assert "First" in call("shell", "turn", "plan", "--input", str(plan))["text"]
    assert call("shell", "turn", "plan", "--input", "-", stdin={"items": []}, status=2)["error"]


def test_workspace_and_search(tab):
    def page(action, content):
        return call("shell", "page", action, "--input", "-", stdin={"ticket": "ART001", "page": content})

    assert call("shell", "workspace", "folders", "ART001")["folders"][0]["address"] == "@ART001"
    assert call("shell", "path", "locate", "@ART001")["paths"][0]["canonical"] == "@ART001"
    assert call("shell", "project", "board", "Studio")["tickets"][0]["number"] == "ART001"
    assert call("shell", "workspace", "open", "--input", "-", stdin={"existing": "ART001"})["tab"]
    search = {"search": "s_abcdef", "in": ["@Studio"], "query": "Sky"}
    page("open", search)
    result = call("shell", "search", "replace", "--input", "-",
                  stdin={"ticket": "ART001", "page": {**search, "query": "Blue"}})
    assert result["open"][0]["query"] == "Blue"
    report = '---\nformat: "duet-search-results/1"\nsearch: "s_abcdef"\n---\nFound'
    call("shell", "search", "save", "--input", "-",
         stdin={"ticket": "ART001", "search": "s_abcdef", "text": report})
    path = tab / "searches/s_abcdef.md"
    assert path.read_text(encoding="utf-8") == report
    assert page("close", {"search": "s_abcdef"})["deleted"] and not path.exists()


def test_missing_neighbor_is_not_null(scanned):
    first, second = [call("shell", "tab", "new")["tab"]["new"] for _ in range(2)]
    request = {"to": "active", "tab": first}
    assert call("shell", "tab", "place", "--input", "-", stdin=request)["active"] == [first, second]
    assert call("shell", "tab", "place", "--input", "-", stdin={**request, "before": None})["active"] == [second, first]


def test_legacy_server_blocks_writes_but_not_reads(scanned):
    path = scanned / ".locks/server.lock"
    path.write_bytes(json.dumps({"pid": os.getpid(), "port": 1234}).encode())
    with path.open("a+b") as handle:
        assert locks.try_lock(handle, SERVER_LOCK_OFFSET)
        assert "backend" in call("ticket", "create", "Sky", "--code", "ART", status=1)["error"]
        assert call("project", "list")["projects"]
        assert not (scanned.parent / "Studio/work").exists()
    assert call("ticket", "create", "Sky", "--code", "ART")["tickets"][0]["number"] == "ART001"


def test_two_creators_wait_for_the_owner_then_choose_distinct_numbers(scanned):
    with ThreadPoolExecutor(2) as pool:
        with (scanned / ".locks/tickets.lock").open("a+b") as handle:
            assert locks.try_lock(handle)
            jobs = [pool.submit(call, "ticket", "create", name, "--code", "ART") for name in ("Red", "Blue")]
            time.sleep(0.5)
            assert not any(job.done() for job in jobs)
            assert not (scanned.parent / "Studio/work").exists()
        assert sorted(job.result()["tickets"][0]["number"] for job in jobs) == ["ART001", "ART002"]


def test_page_save_waits_for_disk_and_survives_a_move(tab, scanned):
    page = {"ticket": "ART001", "page": {"url": "https://example.org"}}
    call("shell", "page", "open", "--input", "-", stdin=page)
    with ThreadPoolExecutor(2) as pool:
        with (scanned / ".locks/ticket-folder-ART001.lock").open("a+b") as handle:
            assert locks.try_lock(handle)
            save = pool.submit(call, "shell", "page", "save", "--input", "-", stdin=page)
            move = pool.submit(call, "ticket", "move", "ART001", "--to", "backlog")
            time.sleep(0.4)
            assert not save.done() and not move.done() and tab.exists()
        assert save.result()["ok"]
        target = Path(move.result()["tickets"][0]["folder"])
    pages = yaml.safe_load((target / "bb-open-pages.yaml").read_bytes())
    assert pages["front"] == page["page"] and page["page"] in pages["open"]
    assert not tab.exists()


def test_agents_first_install_and_broadcast(tab, scanned):
    agent = scanned.parent / "Studio/instructions/art/agents/Editor.md"
    agent.parent.mkdir(parents=True)
    agent.write_text("---\nname: Editor\nicon: A\ndescription: Review art\n---\nRead the draft.\n", encoding="utf-8")
    assert call("agent", "list", "--ticket", "ART001")["agents"][0]["name"] == "Editor"
    with ThreadPoolExecutor(2) as pool:
        with (scanned / ".locks/instructions-deploy.lock").open("a+b") as handle:
            assert locks.try_lock(handle)
            first = pool.submit(call, "instructions", "deploy", "Editor", "--ticket", "ART001")
            broadcast = pool.submit(call, "instructions", "deploy", "Editor")
            time.sleep(0.4)
            assert not first.done() and not broadcast.done()
        installed = Path(first.result()["path"])
        assert broadcast.result()["status"] == "ok"
    # Also cover the order in which the tab already existed when discovery ran.
    assert call("instructions", "deploy", "Editor")["status"] == "ok"
    assert "Read the draft." in (installed / ".codex/duet-instructions.md").read_text(encoding="utf-8")
    assert call("instructions", "deploy", "@Unknown")["status"] == "unknown"


def test_scan_and_layout_are_serialized_without_blocking_other_readers(scanned):
    with ThreadPoolExecutor(4) as pool:
        with (scanned / ".locks/project-scan.lock").open("a+b") as scan, \
                (scanned / ".locks/workspace-tab-layout.lock").open("a+b") as tabs:
            assert locks.try_lock(scan) and locks.try_lock(tabs)
            scans = [pool.submit(call, "project", "scan") for _ in range(2)]
            creates = [pool.submit(call, "shell", "tab", "new") for _ in range(2)]
            assert call("project", "list")["projects"]
            assert not any(job.done() for job in [*scans, *creates])
        for job in scans:
            assert job.result()["status"] in ("completed", "skipped")
        assert {job.result()["tab"]["new"] for job in creates} == {"new-1", "new-2"}
    assert json.loads((scanned / "data/projects.json").read_bytes()) == call("project", "list")


def test_worktree_lock_precedes_git_and_the_shelves_remain_readable(scanned):
    call("ticket", "create", "Sky", "--code", "ART")
    with ThreadPoolExecutor(1) as pool:
        with (scanned / ".locks/ticket-worktrees.lock").open("a+b") as handle:
            assert locks.try_lock(handle)
            job = pool.submit(call, "ticket", "add-worktree", "ART001", "--repo", "Missing",
                              "--branch", "ART001_Sky", status=1)
            assert call("ticket", "show", "ART001")["tickets"]
            time.sleep(0.3)
            assert not job.done()
        assert job.result()["is_error"]


def test_assign_code_refreshes_registry(scanned):
    project = scanned.parent / "Studio" / "Paint"
    index = project / "INDEX.md"
    index.write_text(index.read_text(encoding="utf-8").replace("ticket-code: inherit\n", ""), encoding="utf-8")
    call("project", "scan")
    result = call("shell", "project", "assign-code", "--input", "-", stdin={"project": "Paint", "own": "INK"})
    assert result["code"] == "INK" and result["scan_error"] is None
    assert call("project", "list")["projects"][1]["ticket_code"] == "INK"


@pytest.mark.parametrize("args", [[], ["ticket"], ["ticket", "move"]])
def test_help_with_json_is_a_usage_error(args):
    assert call(*args, "--help", status=2)["code"] == "BAD_REQUEST"


def test_a_probe_is_not_a_running_server(scanned, monkeypatch):
    # The file survives a stop. The first probe loses to another CLI, not a server.
    path = scanned / ".locks/server.lock"
    path.write_text('{"pid":111,"port":19680}', encoding="utf-8")
    real = locks.try_lock
    attempts = []

    def collide_once(handle, offset):
        attempts.append(offset)
        return len(attempts) > 1 and real(handle, offset)

    monkeypatch.setattr(locks, "try_lock", collide_once)
    backend.check_writer(scanned)
    assert attempts == [SERVER_LOCK_OFFSET, SERVER_LOCK_OFFSET]


def test_relative_project_path_is_not_an_agent(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for target in (".", "./Studio"):
        _, fields = usage.parse(["instructions", "deploy", target])
        assert fields["target"] == str(Path(target).absolute())
    for target in ("Editor", "@Studio", "@Studio/instructions/art"):
        _, fields = usage.parse(["instructions", "deploy", target])
        assert fields["target"] == target


def test_blocked_roots_are_reported_together_before_any_action(scanned):
    # A missing cloud drive, an empty mount point and a file in place of a
    # directory. All three must be named even for a ticket in a healthy root.
    base = scanned.parent
    blocked = [base / "Offline", base / "Empty mount", base / "Not a folder"]
    blocked[1].mkdir()
    blocked[2].touch()
    config = base / "settings.json"
    original = config.read_bytes()
    config.write_text(json.dumps({"root_workspace_folders": ["@Studio", *map(str, blocked)]}), encoding="utf-8")
    before = {path: path.read_bytes() for path in (scanned / "data").iterdir()}
    for args in (("ticket", "create", "Sky", "--code", "ART"), ("ticket", "show", "ART001"),
                 ("project", "scan"), ("project", "list"), ("shell", "tab", "new")):
        error = call(*args, status=1)
        assert error["code"] == "UNAVAILABLE"
        for folder in blocked:
            assert str(folder) in error["error"]
        assert "together" in error["error"] and "stop and tell the user" in error["error"]
        assert str(base / "Studio") not in error["error"]
    text = call("orient", "@Studio", status=1, machine=False)
    assert all(str(folder) in text for folder in blocked)
    assert before == {path: path.read_bytes() for path in (scanned / "data").iterdir()}
    assert not (base / "Studio/work").exists() and not (scanned / "workspaces").exists()
    assert call("shell", "data-path")["path"]
    assert "project scan" in call("project", "scan", "--help", machine=False)
    config.write_bytes(original)
    assert call("ticket", "create", "Sky", "--code", "ART")["tickets"][0]["number"] == "ART001"


def test_unavailable_settings_do_not_prompt_a_scan_or_create_storage(profile):
    (profile.parent / "settings.json").unlink()
    profile.rmdir()
    error = call("project", "scan", status=1)["error"]
    assert str(profile) in error and "settings.json" in error
    assert "Cannot determine the project roots" in error
    assert not profile.exists()


@pytest.mark.skipif(os.name == "nt" or getattr(os, "geteuid", lambda: 0)() == 0, reason="POSIX permissions")
def test_directory_listing_and_file_access_are_both_required(scanned):
    root = scanned.parent / "Studio"
    for path, mode in [(root, 0o100), (root / "INDEX.md", 0), (root / "context.json", 0), (scanned, 0)]:
        old = path.stat().st_mode
        try:
            path.chmod(mode)
            body = call("ticket", "create", "Hidden", "--code", "ART", status=1)
        finally:
            path.chmod(old)
        assert str(path if path.is_dir() else root) in body["error"]
        assert path.name in body["error"]
    assert not (root / "work").exists()


def test_unreadable_pointer_does_not_invent_a_root_list():
    message = call("project", "scan", status=1)["error"]
    assert "missing-pointer.json" in message and "Cannot determine the project roots" in message
    assert "request read access" in message


@pytest.mark.skipif(os.name == "nt" or getattr(os, "geteuid", lambda: 0)() == 0, reason="POSIX permissions")
def test_read_only_data_allows_ticket_reads_but_never_skips_locking(scanned):
    call("ticket", "create", "Sky", "--code", "ART")
    directory = scanned / ".locks"
    lock = directory / "tickets.lock"
    lock.chmod(0o444)
    directory.chmod(0o555)
    try:
        assert call("ticket", "show", "ART001")["tickets"][0]["number"] == "ART001"
        with lock.open("rb") as held, ThreadPoolExecutor(1) as pool:
            assert locks.try_lock(held)
            job = pool.submit(call, "ticket", "show", "ART001")
            try:
                time.sleep(0.4)
                assert not job.done()
            finally:
                locks.unlock(held)
            assert job.result()["tickets"][0]["number"] == "ART001"
    finally:
        directory.chmod(0o755)
        lock.chmod(0o644)
    lock.unlink()
    directory.chmod(0o555)
    try:
        error = call("ticket", "show", "ART001", status=1, machine=False)
        assert str(directory) in error and "write access" in error
        assert "partially updated" not in error and "duet ticket show" not in error
    finally:
        directory.chmod(0o755)


def test_denied_lock_metadata_does_not_hide_other_blocked_roots(scanned, monkeypatch):
    from duet.core import access, config

    lock = scanned / ".locks/tickets.lock"
    root = scanned.parent / "Offline"
    original = Path.stat

    def deny(path, *args, **kwargs):
        if path == lock:
            raise PermissionError(13, "Permission denied", str(path))
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", deny)
    monkeypatch.setattr(config, "get_root_workspace_folders", lambda: [str(root)])
    with pytest.raises(access.AccessError) as caught:
        access.require_cli_access(scanned, "ticket show")
    assert str(root) in str(caught.value) and str(lock.parent) in str(caught.value)


def test_orient_distillation_and_meta_integrity(scanned):
    studio = scanned.parent / "Studio"
    paint = studio / "Paint"
    # Live `"meta": true` in `context.json` is enforced across garden, ticket, and operational CLI calls.
    garden = call("orient", str(Path.home()))
    assert garden["kind"] == "garden" and not garden["is_error"]
    assert any(r["address"] == "@Studio/INDEX.md" for r in garden["reading"])

    (studio / "context.json").write_text('{"version":4,"meta":false}', encoding="utf-8")
    err = call("orient", str(Path.home()), status=1)
    assert err["is_error"] and "meta-enterprise" in err["text"]
    assert "meta-enterprise" in call("orient", "@Studio", status=1)["text"]
    # Corrupting context.json must NOT fall back to the stale DB meta=True flag, while `project list` and `project scan` stay unblocked.
    (studio / "context.json").write_text("{corrupt", encoding="utf-8")
    assert call("orient", "@Studio", status=1)["is_error"]
    assert call("project", "list")["projects"]
    (studio / "context.json").write_text('{"version":4,"meta":true}', encoding="utf-8")
    assert call("project", "scan")["status"] == "completed"

    # Unrecognized bare targets fail loudly instead of silently returning garden orientation.
    forgot_at = call("orient", "Paint", status=1)
    assert forgot_at["is_error"] and "@Paint" in forgot_at["text"]
    missing_dir = call("orient", str(scanned.parent / "no-such-folder"), status=1)
    assert missing_dir["is_error"] and "does not exist" in missing_dir["text"]

    # Project subfolder walk-up + project modules reporting.
    mod_dir = studio / "instructions/art/modules/sketch"
    mod_dir.mkdir(parents=True)
    (mod_dir / "main.md").write_text("---\nread_when: sketching\n---\nSketch body.\n", encoding="utf-8")
    (paint / "context.json").write_text(
        '{"version":4,"modules":["@Studio/instructions/art/modules/sketch"]}', encoding="utf-8"
    )
    deep = paint / "drafts/2026"
    deep.mkdir(parents=True)
    proj_orient = call("orient", str(deep))
    assert proj_orient["kind"] == "project" and proj_orient["project"]["name"] == "Paint"
    assert "art:sketch" in proj_orient["modules"] and "`art:sketch`" in proj_orient["text"]

    # Multi-root directory list + ticket distillation + BB tab agent environment folder.
    t_studio = call("ticket", "create", "RootTask", "--project", "Studio")["tickets"][0]
    ticket = call("ticket", "create", "Canvas", "--project", "Paint")["tickets"][0]
    ticket_folder = Path(ticket["folder"])
    multi = call("orient", str(studio), str(ticket_folder))
    assert multi["kind"] == "ticket" and multi["ticket"]["number"] == "ART002"
    assert "art:sketch" in multi["modules"]

    # Mixed ticket + extra `@Project` target includes the extra project's modules.
    mixed = call("orient", f"@{t_studio['number']}", "@Paint")
    assert mixed["kind"] == "ticket" and "art:sketch" in mixed["modules"]

    # Multiple tickets emit a clear Note; missing ticket still returns meta-enterprise reading.
    two_tickets = call("orient", "@ART001", "@ART002")
    assert "Multiple tickets were given" in two_tickets["text"]
    missing_ticket = call("orient", "@ART999", status=1)
    assert missing_ticket["is_error"] and any(r["address"] == "@Studio/INDEX.md" for r in missing_ticket["reading"])

    # `@Repo.git` address is accepted directly by `duet orient`.
    repo_clone = scanned / "repos/Palette.git"
    repo_clone.mkdir(parents=True)
    (repo_clone / "README.md").write_text("# Palette\n", encoding="utf-8")
    repo_orient = call("orient", "@Palette.git")
    assert repo_orient["kind"] == "repository" and repo_orient["repository"]["address"] == "@Palette.git"

    bb_env = scanned / "workspaces/bb/ART/ART002/Editor"
    bb_env.mkdir(parents=True)
    from_bb = call("orient", str(bb_env))
    assert from_bb["kind"] == "ticket" and from_bb["ticket"]["number"] == "ART002"

    # `--json` before subcommand, and human-readable `agent list` + `instructions deploy`.
    pre_json = subprocess.run([*CLI, "--json", "project", "list"], capture_output=True, timeout=30, check=True)
    assert [p["name"] for p in json.loads(pre_json.stdout.decode())["projects"]] == ["Studio", "Paint"]

    agent = studio / "instructions/art/agents/Editor.md"
    agent.parent.mkdir(parents=True, exist_ok=True)
    agent.write_text(
        '---\nname: Editor\nicon: 🎨\ndescription: Art editor\nmodules:\n  - "@Studio/instructions/art/modules/sketch"\n---\nPrompt.\n\n{{{duet.catalog}}}\n',
        encoding="utf-8",
    )
    human_agents = call("agent", "list", machine=False)
    assert "Editor" in human_agents and "@Studio" in human_agents and "Art editor" in human_agents
    human_deploy = call("instructions", "deploy", "Editor", machine=False)
    assert "Deployed agent instructions" in human_deploy and "Editor" in human_deploy


def test_module_list_load_and_run(scanned):
    studio = scanned.parent / "Studio"
    bundle = studio / "instructions/art"
    py_mod = bundle / "modules/sketch"
    (py_mod / "scripts").mkdir(parents=True)
    (py_mod / "references").mkdir(parents=True)
    (py_mod / "main.md").write_text("---\nread_when: sketching\n---\nRead `references/tips.md`.\n", encoding="utf-8")
    (py_mod / "references/tips.md").write_text("Sharp pencil.\n", encoding="utf-8")
    (py_mod / "scripts/echo_args.py").write_text(
        '"""Echo resolved arguments."""\nimport json, sys\n'
        'if __name__ == "__main__":\n    print(json.dumps(sys.argv[1:]))\n',
        encoding="utf-8",
    )
    skill_mod = bundle / "modules/palette"
    skill_mod.mkdir(parents=True)
    (skill_mod / "SKILL.md").write_text("---\nname: palette\ndescription: Pick colors\n---\nUse {{raw}} colors.\n", encoding="utf-8")
    agent = bundle / "agents/Editor.md"
    agent.parent.mkdir(parents=True)
    agent.write_text(
        '---\nname: Editor\nmodules:\n  - "@Studio/instructions/art/modules/sketch"\n  - "@Studio/instructions/art/modules/palette"\n---\nPrompt.\n',
        encoding="utf-8",
    )

    listed = call("module", "list")["modules"]
    assert {m["name"] for m in listed} == {"art:palette", "art:sketch"}

    loaded_main = call("module", "load", "art:sketch")
    assert loaded_main["entry"]["path"].endswith("main.md")
    assert any(r["path"].endswith("references/tips.md") for r in loaded_main["references"])
    assert any(c["script"] == "echo_args.py" for c in loaded_main["commands"])
    assert "duet module run art:sketch echo_args.py" in call("module", "load", "art:sketch", machine=False)
    assert "Entry:" in call("module", "load", "art:palette", machine=False)
    # Bare module name reaches `locate_module` and suggests `<bundle>:<module>`.
    short_err = call("module", "load", "sketch", status=1)
    assert 'Use "art:sketch" instead.' in short_err["error"]

    ticket = call("ticket", "create", "Frame", "--code", "ART")["tickets"][0]
    expected_note = str(Path(ticket["folder"]) / "Note.md")
    proc = subprocess.run(
        [*CLI, "module", "run", "art:sketch", "echo_args.py", "--",
         "@ART001/Note.md", "--out=@ART001/out.txt", "@@literal", "--help", "--json"],
        cwd=Path.home(), capture_output=True, timeout=30, check=True,
    )
    assert json.loads(proc.stdout.decode().strip()) == [
        expected_note,
        f"--out={Path(ticket['folder']) / 'out.txt'}",
        "@literal",
        "--help",
        "--json",
    ]
