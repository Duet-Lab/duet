"""Tests for `claude_wrapper.py`, the program Duet puts in front of every `claude` launch.

Most tests run the wrapper as the launcher does: a copy of the script in a temporary
`DuetData/bin/claude-wrapper-releases/<id>/`, run with `python -I -S` as a real process
in a workspace folder, in front of a fake `claude` that prints its arguments as JSON.
The fake reports its pid too, so a test can see that the wrapper became `claude` rather
than starting it. The child environment is built from scratch: `HOME` and
`CLAUDE_CONFIG_DIR` point into the temporary folder, never at the real `~/.claude`.
"""

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import textwrap
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import claude_wrapper as wrapper

SOURCE = Path(__file__).parent.parent / "claude_wrapper.py"
NAME_CASES = Path(__file__).parents[3] / "tests" / "shared" / "workspace-name-cases.json"
CHAT = ["--output-format", "stream-json", "--verbose", "--input-format", "stream-json"]
SESSION = "3f2b8c1e-7a4d-4e9b-9c2a-1d5e6f7a8b9c"
TAKEN_RE = r"--- taken \d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z pid (\d+)\n"
posix_only = pytest.mark.skipif(os.name == "nt", reason="the fake claude is a shell script")

FAKE_CLAUDE = """\
import json, os, sys
print(json.dumps({"argv": sys.argv[1:], "pid": os.getpid(), "stdin": sys.stdin.read()}))
sys.exit(int(os.environ.get("FAKE_CLAUDE_EXIT", "0")))
"""


def workspace_name_cases() -> list[dict]:
    return json.loads(NAME_CASES.read_text(encoding="utf-8"))["cases"]


@dataclass
class Launch:
    returncode: int
    stdout: str
    stderr: str
    pid: int

    @property
    def claude(self) -> dict:
        return json.loads(self.stdout)

    @property
    def argv(self) -> list[str]:
        return self.claude["argv"]


class World:
    """A temporary DuetData with an installed wrapper release, a workspace and a home."""

    def __init__(self, root: Path):
        self.root = root
        self.duet = root / "DuetData"
        release_id = hashlib.sha256(SOURCE.read_bytes()).hexdigest()[:16]
        release = self.duet / "bin" / "claude-wrapper-releases" / release_id
        release.mkdir(parents=True)
        self.script = release / "claude_wrapper.py"
        shutil.copyfile(SOURCE, self.script)
        self.home = root / "home"
        self.home.mkdir()
        fake = root / "fake"
        fake.mkdir()
        (fake / "fake_claude.py").write_text(FAKE_CLAUDE, encoding="utf-8")
        self.claude = fake / "claude"
        self.claude.write_text(
            f'#!/bin/sh\nexec "{sys.executable}" -I "{fake / "fake_claude.py"}" "$@"\n',
            encoding="utf-8")
        self.claude.chmod(0o755)
        self.workspace = self.make_workspace(root / "Desk", "---\nfolder-type: workspace\nname: DuetDev\n---\n")

    def make_workspace(self, folder: Path, index: str | bytes, context: str = '{"version": 4}') -> Path:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "context.json").write_text(context, encoding="utf-8")
        data = index if isinstance(index, bytes) else index.encode("utf-8")
        (folder / "INDEX.md").write_bytes(data)
        return folder

    def launches(self, name: str = "DuetDev") -> Path:
        return self.duet / "workspaces" / name / "chatLaunches"

    def log(self, name: str = "DuetDev") -> str:
        return (self.launches(name) / "wrapper.log").read_text(encoding="utf-8")

    def env(self, **extra: str) -> dict[str, str]:
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(self.home)}
        env.update(extra)
        return env

    def command(self, args: list[str]) -> list[str]:
        return [sys.executable, "-I", "-S", str(self.script), str(self.claude), *args]

    def run(self, *args: str, cwd: Path | None = None, env: dict | None = None,
            stdin: str = "") -> Launch:
        process = subprocess.Popen(self.command(list(args)), cwd=cwd or self.workspace,
                                   env=env or self.env(), stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8")
        out, err = process.communicate(stdin, timeout=60)
        return Launch(process.returncode, out, err, process.pid)

    def publish(self, agent: str | None = "Socrates", *, deadline: datetime | None = None,
                rand: str = "7f3a91c2", body: str | None = None, name: str = "DuetDev") -> str:
        """A pending request as the extension writes it; `agent=None` is the plain chat's,
        with no `agent:` line."""
        deadline = deadline or datetime.now(timezone.utc) + timedelta(seconds=15)
        request_id = f"{deadline:%Y%m%d%H%M%S}_{rand}"
        folder = self.launches(name)
        folder.mkdir(parents=True, exist_ok=True)
        if body is None:
            agent_line = f"agent: {agent}\n" if agent is not None else ""
            body = (f"protocol: 1\n{agent_line}created: 2026-11-28T15:30:00.123Z\n"
                    f"workspace: {name}\n")
        (folder / f"{request_id}.txt").write_bytes(body.encode("utf-8"))
        return request_id

    def history(self, session: str, records: list[dict], config: Path | None = None,
                project: str = "-Users-me-Desk") -> Path:
        folder = (config or self.home / ".claude") / "projects" / project
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{session}.jsonl"
        path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
        return path


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


def decisions(log: str) -> list[str]:
    return re.findall(r"^decision: (.*)$", log, re.M)


def real_history(session: str, agent: str, owner_session: str | None = None) -> list[dict]:
    """A history as Claude Code 2.1.332 writes it: the agent record is not first."""
    return [
        {"type": "ai-title", "aiTitle": "Refactor", "sessionId": session},
        {"type": "session-owner", "owner": "vscode", "sessionId": session},
        {"type": "user", "message": {"role": "user", "content": "mentions agent-setting"}},
        {"type": "agent-setting", "agentSetting": agent, "sessionId": owner_session or session},
        {"type": "agent-setting", "agentSetting": "later", "sessionId": session},
    ]


# --- workspace name ------------------------------------------------------------------


@pytest.mark.parametrize("case", workspace_name_cases(), ids=lambda case: case["label"])
def test_shared_workspace_name_cases(case: dict) -> None:
    assert wrapper.workspace_name_from_head(case["head"]) == case["name"]


@pytest.mark.parametrize("case", workspace_name_cases(), ids=lambda case: case["label"])
def test_shared_workspace_name_cases_read_from_disk(case: dict, tmp_path: Path) -> None:
    (tmp_path / "context.json").write_text('{"version": 4}', encoding="utf-8")
    (tmp_path / "INDEX.md").write_bytes(case["head"].encode("utf-8"))
    assert wrapper.read_workspace_name(str(tmp_path)) == case["name"]


# Where JavaScript and Python disagree on whitespace, `.` and `$`; the expected names
# were computed with the extension's rule in Node.
@pytest.mark.parametrize(("head", "name"), [
    ("---\nname: a\x1c\n---\n", "a\x1c"),            # not JS whitespace, Python's isspace
    ("---\nname: a\x85\n---\n", "a\x85"),
    ("---\nname: \ufeffa\ufeff\n---\n", "a"),         # JS whitespace, not Python's
    ("---\nname: a\u200b\n---\n", "a\u200b"),
    ("---\nname: a\rb\n---\n", None),                 # a lone CR fails JS `.`
    ("---\nname: a\u2028b\n---\n", None),
    ("---\r\r\nname: x\n", None),
    ("\ufeff\ufeff---\nname: x\n", None),             # one BOM is dropped, not two
    ('---\nname: "a" #c #d\n---\n', "a"),
    ("---\nname:\u3000#x\n---\n", "#x"),
    ("---\nname: a\u00a0#x\n---\n", "a"),
    ('---\nname: """\n---\n', '"'),
    ("---\nname\u3000: \x85x\n---\n", "\x85x"),
])
def test_workspace_name_follows_javascript_rules(head: str, name: str | None) -> None:
    assert wrapper.workspace_name_from_head(head) == name


@pytest.mark.parametrize("context", [
    '{"version": true}', '{"version": "4"}', '{"version": null}', '{"versions": 4}',
    '[4]', '4', '{"version": NaN}', '{"version": Infinity}', "not json", "",
    '\ufeff{"version": 4}',
])
def test_context_without_numeric_version_is_not_a_workspace(context: str, tmp_path: Path) -> None:
    (tmp_path / "context.json").write_text(context, encoding="utf-8")
    (tmp_path / "INDEX.md").write_text("---\nname: DuetDev\n---\n", encoding="utf-8")
    assert wrapper.read_workspace_name(str(tmp_path)) is None


@pytest.mark.parametrize("context", ['{"version": 4}', '{"version": 4.5}', '{"version": -1, "x": []}'])
def test_context_with_numeric_version_is_a_workspace(context: str, tmp_path: Path) -> None:
    (tmp_path / "context.json").write_text(context, encoding="utf-8")
    (tmp_path / "INDEX.md").write_text("---\nname: DuetDev\n---\n", encoding="utf-8")
    assert wrapper.read_workspace_name(str(tmp_path)) == "DuetDev"


def test_workspace_without_index_has_no_name(tmp_path: Path) -> None:
    (tmp_path / "context.json").write_text('{"version": 4}', encoding="utf-8")
    assert wrapper.read_workspace_name(str(tmp_path)) is None


def test_head_cut_inside_a_character_still_gives_the_name(tmp_path: Path) -> None:
    prefix = "---\nname: МетаЛаб\n---\n\n"
    filler = "x" * (wrapper.HEAD_BYTES - len(prefix.encode("utf-8")) - 1)
    data = (prefix + filler + "Ж" * 10).encode("utf-8")  # byte 8192 falls inside a "Ж"
    assert len(data) > wrapper.HEAD_BYTES
    (tmp_path / "context.json").write_text('{"version": 4}', encoding="utf-8")
    (tmp_path / "INDEX.md").write_bytes(data)
    assert wrapper.read_workspace_name(str(tmp_path)) == "МетаЛаб"


def test_name_beyond_the_head_is_not_read(tmp_path: Path) -> None:
    data = ("---\ndescription: " + "y" * wrapper.HEAD_BYTES + "\nname: Late\n---\n").encode("utf-8")
    (tmp_path / "context.json").write_text('{"version": 4}', encoding="utf-8")
    (tmp_path / "INDEX.md").write_bytes(data)
    assert wrapper.read_workspace_name(str(tmp_path)) is None


@posix_only
@pytest.mark.parametrize(("index", "name"), [
    ("---\nname: DuetDev\n---\n", "DuetDev"),
    ('---\nname: "Duet Dev" # desk\n---\n', "Duet Dev"),
    ("\ufeff---\r\nname: 'МетаЛаб'\r\n---\r\n", "МетаЛаб"),
])
def test_launch_folder_is_named_after_the_workspace(world: World, index: str, name: str) -> None:
    folder = world.make_workspace(world.root / "Other", index)
    launch = world.run(*CHAT, cwd=folder)
    assert launch.argv == [*CHAT]
    assert decisions(world.log(name)) == ["new-chat-default"]


# --- windows that are not Duet workspaces --------------------------------------------


@posix_only
@pytest.mark.parametrize("make", [
    lambda w, f: f.mkdir(),
    lambda w, f: w.make_workspace(f, "---\nname: Desk\n---\n", '{"version": true}'),
    lambda w, f: w.make_workspace(f, "---\nname: ~\n---\n"),
    lambda w, f: w.make_workspace(f, "# no frontmatter\n"),
], ids=["plain folder", "version true", "null name", "no frontmatter"])
def test_window_that_is_not_a_workspace_launches_unchanged_without_a_log(world: World, make) -> None:
    folder = world.root / "Plain"
    make(world, folder)
    launch = world.run(*CHAT, cwd=folder)
    assert launch.returncode == 0
    assert launch.argv == CHAT
    assert launch.stderr == ""
    assert not (world.duet / "workspaces").exists()


@pytest.mark.parametrize(("name", "ok"), [
    ("DuetDev", True), ("Duet Dev", True), ("МетаЛаб", True), ("a.b", True),
    (".", False), ("..", False), ("../x", False), ("a/b", False), ("a\\b", False),
    (".hidden", False), ("a\x7fb", False), ("a\x85b", False),
])
def test_launch_folder_name_follows_the_extension(name: str, ok: bool) -> None:
    assert wrapper.is_launch_folder_name(name) is ok


@posix_only
@pytest.mark.parametrize("name", ["../Escape", "a/b", ".hidden"])
def test_workspace_name_that_cannot_name_a_folder_launches_unchanged_without_a_log(
        world: World, name: str) -> None:
    folder = world.make_workspace(world.root / "Odd", f"---\nname: {name}\n---\n")
    assert world.run(*CHAT, cwd=folder).argv == CHAT
    assert not (world.duet / "workspaces").exists()
    assert not (world.duet / "Escape").exists()


@posix_only
def test_script_outside_a_release_folder_launches_unchanged_without_a_log(world: World) -> None:
    loose = world.duet / "bin" / "claude_wrapper.py"
    shutil.copyfile(SOURCE, loose)
    request_id = world.publish()
    command = [sys.executable, "-I", "-S", str(loose), str(world.claude), *CHAT]
    done = subprocess.run(command, cwd=world.workspace, env=world.env(), input="",
                          capture_output=True, text=True, timeout=60, encoding="utf-8")
    assert json.loads(done.stdout)["argv"] == CHAT
    assert not (world.launches() / "wrapper.log").exists()
    assert (world.launches() / f"{request_id}.txt").exists()


# --- new chats -----------------------------------------------------------------------


@posix_only
def test_new_chat_takes_the_pending_request(world: World) -> None:
    request_id = world.publish("Socrates")
    launch = world.run(*CHAT)
    assert launch.argv == [*CHAT, "--agent", "Socrates"]
    assert launch.claude["pid"] == launch.pid  # the wrapper became claude
    assert not (world.launches() / f"{request_id}.txt").exists()
    taken = (world.launches() / f"_{request_id}.txt").read_text(encoding="utf-8")
    body, claim = taken.split("--- taken", 1)
    assert body == ("protocol: 1\nagent: Socrates\ncreated: 2026-11-28T15:30:00.123Z\n"
                    "workspace: DuetDev\n")
    match = re.fullmatch(TAKEN_RE + "result: agent-added\n", "--- taken" + claim)
    assert match and int(match.group(1)) == launch.pid
    log = world.log()
    assert decisions(log) == [f"new-chat-agent {request_id} Socrates"]
    assert f"arg {len(CHAT) + 1} [+]: --agent\n" in log
    assert f"arg {len(CHAT) + 2} [+]: Socrates\n" in log
    assert f"arg 1: {CHAT[0]}\n" in log


@posix_only
def test_request_without_a_final_newline_gets_its_claim_on_a_line_of_its_own(world: World) -> None:
    request_id = world.publish(body="protocol: 1\nagent: Socrates")
    assert world.run(*CHAT).argv[-2:] == ["--agent", "Socrates"]
    taken = (world.launches() / f"_{request_id}.txt").read_text(encoding="utf-8")
    assert re.fullmatch("protocol: 1\nagent: Socrates\n" + TAKEN_RE + "result: agent-added\n", taken)


@posix_only
def test_new_chat_without_a_request_launches_unchanged(world: World) -> None:
    launch = world.run(*CHAT)
    assert launch.argv == CHAT
    assert decisions(world.log()) == ["new-chat-default"]


@posix_only
def test_earliest_deadline_is_taken_first(world: World) -> None:
    now = datetime.now(timezone.utc)
    late = world.publish("Late", deadline=now + timedelta(seconds=14), rand="00000001")
    early = world.publish("Early", deadline=now + timedelta(seconds=10), rand="ffffffff")
    assert world.run(*CHAT).argv[-1] == "Early"
    assert world.run(*CHAT).argv[-1] == "Late"
    assert {p.name for p in world.launches().glob("_*.txt")} == {f"_{early}.txt", f"_{late}.txt"}


@posix_only
def test_two_concurrent_new_chats_share_one_request(world: World) -> None:
    request_id = world.publish("Socrates")
    gate = threading.Barrier(2)
    results: list[Launch] = []

    def start() -> None:
        gate.wait()
        results.append(world.run(*CHAT))

    threads = [threading.Thread(target=start) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    argvs = sorted((launch.argv for launch in results), key=len)
    assert argvs == [CHAT, [*CHAT, "--agent", "Socrates"]]
    assert sorted(decisions(world.log())) == [f"new-chat-agent {request_id} Socrates",
                                              "new-chat-default"]
    taken = (world.launches() / f"_{request_id}.txt").read_text(encoding="utf-8")
    assert taken.count("--- taken") == 1 and taken.count("result:") == 1


@posix_only
def test_plain_chat_request_is_taken_and_launches_unchanged(world: World) -> None:
    request_id = world.publish(None)
    launch = world.run(*CHAT)
    assert launch.argv == CHAT
    assert launch.claude["pid"] == launch.pid
    assert not (world.launches() / f"{request_id}.txt").exists()
    taken = (world.launches() / f"_{request_id}.txt").read_text(encoding="utf-8")
    match = re.fullmatch("protocol: 1\ncreated: 2026-11-28T15:30:00.123Z\nworkspace: DuetDev\n"
                         + TAKEN_RE + "result: no-agent\n", taken)
    assert match and int(match.group(1)) == launch.pid
    log = world.log()
    assert decisions(log) == [f"new-chat-plain {request_id}"]
    assert "[+]" not in log


@posix_only
def test_plain_chat_request_without_anything_but_the_protocol_is_plain(world: World) -> None:
    request_id = world.publish(body="protocol: 1")
    assert world.run(*CHAT).argv == CHAT
    taken = (world.launches() / f"_{request_id}.txt").read_text(encoding="utf-8")
    assert re.fullmatch("protocol: 1\n" + TAKEN_RE + "result: no-agent\n", taken)
    assert decisions(world.log()) == [f"new-chat-plain {request_id}"]


@posix_only
@pytest.mark.parametrize("body", ["protocol: 2\n", "created: 2026-11-28T15:30:00.123Z\n"])
def test_plain_chat_request_of_another_protocol_is_refused(world: World, body: str) -> None:
    request_id = world.publish(body=body)
    assert world.run(*CHAT).argv == CHAT
    taken = (world.launches() / f"_{request_id}.txt").read_text(encoding="utf-8")
    assert "result: no-agent" not in taken
    assert re.search(r"result: error protocol (2 unsupported|missing), wrapper protocol 1\n\Z", taken)
    assert decisions(world.log())[0].startswith(f"new-chat-error {request_id} protocol ")


@posix_only
def test_two_concurrent_new_chats_with_a_plain_and_an_agent_request_take_one_each(
        world: World) -> None:
    now = datetime.now(timezone.utc)
    plain = world.publish(None, deadline=now + timedelta(seconds=14), rand="00000001")
    agent = world.publish("Socrates", deadline=now + timedelta(seconds=15), rand="00000002")
    gate = threading.Barrier(2)
    results: list[Launch] = []

    def start() -> None:
        gate.wait()
        results.append(world.run(*CHAT))

    threads = [threading.Thread(target=start) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    argvs = sorted((launch.argv for launch in results), key=len)
    assert argvs == [CHAT, [*CHAT, "--agent", "Socrates"]]
    assert sorted(decisions(world.log())) == [f"new-chat-agent {agent} Socrates",
                                              f"new-chat-plain {plain}"]
    plain_taken = (world.launches() / f"_{plain}.txt").read_text(encoding="utf-8")
    agent_taken = (world.launches() / f"_{agent}.txt").read_text(encoding="utf-8")
    assert plain_taken.count("--- taken") == 1 and plain_taken.count("result:") == 1
    assert agent_taken.count("--- taken") == 1 and agent_taken.count("result:") == 1
    assert plain_taken.endswith("result: no-agent\n")
    assert agent_taken.endswith("result: agent-added\n")
    assert not list(world.launches().glob("2*.txt"))


@posix_only
def test_expired_request_is_neither_taken_nor_renamed(world: World) -> None:
    request_id = world.publish(deadline=datetime.now(timezone.utc) - timedelta(seconds=2))
    launch = world.run(*CHAT)
    assert launch.argv == CHAT
    assert (world.launches() / f"{request_id}.txt").exists()
    assert decisions(world.log()) == ["new-chat-default"]


@posix_only
def test_files_that_are_not_pending_requests_are_ignored(world: World) -> None:
    folder = world.launches()
    folder.mkdir(parents=True)
    deadline = f"{datetime.now(timezone.utc) + timedelta(seconds=15):%Y%m%d%H%M%S}"
    for name in [f".{deadline}_7f3a91c2.tmp", f"_expired_{deadline}_7f3a91c3.txt",
                 f"{deadline}_7F3A91C4.txt", f"{deadline}_7f3a91c.txt", "notes.txt"]:
        (folder / name).write_text("protocol: 1\nagent: Nobody\n", encoding="utf-8")
    assert world.run(*CHAT).argv == CHAT
    assert decisions(world.log()) == ["new-chat-default"]


@posix_only
def test_agent_name_with_spaces_and_quotes_is_one_word(world: World) -> None:
    world.publish("Dr. \"Socrates\" 'the' Elder")
    assert world.run(*CHAT).argv == [*CHAT, "--agent", "Dr. \"Socrates\" 'the' Elder"]


@posix_only
def test_request_of_another_protocol_is_refused(world: World) -> None:
    request_id = world.publish(body="protocol: 2\nagent: Socrates\n")
    launch = world.run(*CHAT)
    assert launch.argv == CHAT
    taken = (world.launches() / f"_{request_id}.txt").read_text(encoding="utf-8")
    assert re.fullmatch("protocol: 2\nagent: Socrates\n" + TAKEN_RE
                        + "result: error protocol 2 unsupported, wrapper protocol 1\n", taken)
    assert decisions(world.log()) == [
        f"new-chat-error {request_id} protocol 2 unsupported, wrapper protocol 1"]


@posix_only
@pytest.mark.parametrize(("body", "reason"), [
    ("agent: Socrates\n", "protocol missing, wrapper protocol 1"),
    ("protocol: 1\nagent:\n", "agent empty"),
    ("protocol: 1\nagent:   \n", "agent empty"),
    ("protocol: 1\nagent:\nagent: Socrates\n", "agent empty"),
    ("protocol: 1\nagent: Soc\x07rates\n", "agent name has control characters"),
])
def test_request_without_a_usable_agent_is_refused(world: World, body: str, reason: str) -> None:
    request_id = world.publish(body=body)
    assert world.run(*CHAT).argv == CHAT
    taken = (world.launches() / f"_{request_id}.txt").read_text(encoding="utf-8")
    assert taken.endswith(f"result: error {reason}\n")
    assert decisions(world.log()) == [f"new-chat-error {request_id} {reason}"]


@posix_only
def test_request_that_is_not_utf8_is_refused(world: World) -> None:
    request_id = world.publish()
    (world.launches() / f"{request_id}.txt").write_bytes(b"protocol: 1\nagent: \xff\n")
    assert world.run(*CHAT).argv == CHAT
    taken = (world.launches() / f"_{request_id}.txt").read_bytes()
    assert taken.endswith(b"result: error request is not UTF-8\n")


def test_request_fields_split_at_the_first_colon() -> None:
    fields = wrapper.request_fields("protocol : 1\r\nagent:  a: b  \ncreated: 2026-11-28T15:30:00.123Z\n")
    assert fields == {"protocol": "1", "agent": "a: b", "created": "2026-11-28T15:30:00.123Z"}


# --- launches that keep their arguments ----------------------------------------------


@posix_only
@pytest.mark.parametrize("flag", [["--agent", "Plato"], ["--agent=Plato"]])
def test_launch_that_already_has_an_agent_is_unchanged(world: World, flag: list[str]) -> None:
    request_id = world.publish()
    assert world.run(*CHAT, *flag).argv == [*CHAT, *flag]
    assert (world.launches() / f"{request_id}.txt").exists()
    assert decisions(world.log()) == ["already-agent"]


@posix_only
def test_agents_json_flag_is_not_an_agent(world: World) -> None:
    world.publish("Socrates")
    launch = world.run(*CHAT, "--agents={}")
    assert launch.argv == [*CHAT, "--agents={}", "--agent", "Socrates"]


@posix_only
@pytest.mark.parametrize("args", [
    ["auth", "status"],
    ["--setting-sources", "user", "workspace-trust", "--json"],
    ["--input-format=stream-json"],
    ["--input-format", "text", "stream-json"],
])
def test_launch_that_is_not_a_chat_leaves_the_pending_request(world: World, args: list[str]) -> None:
    request_id = world.publish()
    before = (world.launches() / f"{request_id}.txt").read_bytes()
    assert world.run(*args).argv == args
    assert (world.launches() / f"{request_id}.txt").read_bytes() == before
    assert decisions(world.log()) == ["not-chat"]


# --- resumed chats -------------------------------------------------------------------


@posix_only
@pytest.mark.parametrize("resume", [[f"--resume={SESSION}"], ["--resume", SESSION]])
def test_resumed_chat_gets_the_agent_of_its_session(world: World, resume: list[str]) -> None:
    world.history(SESSION, real_history(SESSION, "Socrates"))
    request_id = world.publish("Plato")
    launch = world.run(*CHAT, *resume)
    assert launch.argv == [*CHAT, *resume, "--agent", "Socrates"]
    assert (world.launches() / f"{request_id}.txt").exists()
    assert decisions(world.log()) == ["resume-agent Socrates"]


@posix_only
def test_resumed_fork_gets_the_agent_of_the_original_session(world: World) -> None:
    original = "0a1b2c3d-0000-4000-8000-000000000001"
    world.history(SESSION, real_history(SESSION, "Socrates", owner_session=original),
                  project="-Users-me-Fork")
    assert world.run(*CHAT, f"--resume={SESSION}").argv[-2:] == ["--agent", "Socrates"]


@posix_only
@pytest.mark.parametrize("records", [
    [{"type": "ai-title", "aiTitle": "x"}, {"type": "user", "message": "agent-setting"}],
    [{"type": "agent-setting", "agentSetting": 5}, {"type": "agent-setting", "agentSetting": ""}],
    None,
], ids=["no record", "no string agent", "no history"])
def test_resumed_chat_without_a_session_agent_is_unchanged(world: World, records) -> None:
    if records is not None:
        world.history(SESSION, records)
    world.publish("Plato")
    assert world.run(*CHAT, f"--resume={SESSION}").argv == [*CHAT, f"--resume={SESSION}"]
    assert decisions(world.log()) == ["resume-no-agent"]


@posix_only
@pytest.mark.parametrize("agent", ["a\x00b", "a\ud800b", "a\x07b", "a\x85b"],
                         ids=["NUL", "lone surrogate", "BEL", "C1 control"])
def test_session_agent_that_cannot_be_passed_launches_unchanged(world: World, agent: str) -> None:
    world.history(SESSION, real_history(SESSION, agent))
    launch = world.run(*CHAT, "--resume", SESSION)
    assert launch.returncode == 0
    assert launch.argv == [*CHAT, "--resume", SESSION]
    assert launch.stderr == ""
    assert decisions(world.log()) == ["resume-no-agent"]


@posix_only
def test_broken_history_lines_are_skipped(world: World) -> None:
    path = world.history(SESSION, [])
    path.write_bytes(b'{"type": "agent-setting", "agentSetting"\n'
                     b'\xff"agent-setting"\n'
                     b'["agent-setting"]\n'
                     b'{"type": "agent-setting", "agentSetting": "Socrates"}')
    assert world.run(*CHAT, f"--resume={SESSION}").argv[-2:] == ["--agent", "Socrates"]


@posix_only
def test_resume_without_a_session_id_takes_no_request(world: World) -> None:
    request_id = world.publish()
    assert world.run(*CHAT, "--resume=latest").argv == [*CHAT, "--resume=latest"]
    assert (world.launches() / f"{request_id}.txt").exists()
    assert decisions(world.log()) == ["resume-no-agent"]


@posix_only
def test_history_is_read_from_claude_config_dir(world: World) -> None:
    config = world.root / "other-config"
    world.history(SESSION, real_history(SESSION, "Default"))
    world.history(SESSION, real_history(SESSION, "Configured"), config=config)
    launch = world.run(*CHAT, f"--resume={SESSION}", env=world.env(CLAUDE_CONFIG_DIR=str(config)))
    assert launch.argv[-2:] == ["--agent", "Configured"]
    empty = world.run(*CHAT, f"--resume={SESSION}", env=world.env(CLAUDE_CONFIG_DIR=""))
    assert empty.argv[-2:] == ["--agent", "Default"]


# --- log -----------------------------------------------------------------------------


@posix_only
def test_log_holds_every_argument_and_the_whole_environment(world: World) -> None:
    world.run(*CHAT, "--append-system-prompt=line one\nline two",
              env=world.env(MULTI="first\nsecond\r\nthird", ANTHROPIC_API_KEY="sk-secret"))
    log = world.log()
    assert re.match(r"=== \d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z pid \d+ release [0-9a-f]{16}\n",
                    log)
    assert f"cwd: {world.workspace}\n" in log
    assert f"arg 0: {world.claude}\n" in log
    assert "arg 6: --append-system-prompt=line one\\nline two\n" in log
    assert "env MULTI=first\\nsecond\\r\\nthird\n" in log
    assert "env ANTHROPIC_API_KEY=sk-secret\n" in log  # logged in full (decision R5)
    assert f"env HOME={world.home}\n" in log
    assert all(line.startswith(("===", "cwd: ", "arg ", "env ", "decision: "))
               for line in log.splitlines())


@posix_only
def test_probe_then_chat_logs_both_environments(world: World) -> None:
    probe = world.run(*CHAT, env=world.env(CLAUDE_CODE_CONFIG_PROBE="1"))
    request_id = world.publish("Socrates")
    chat = world.run(*CHAT, env=world.env(CLAUDE_CODE_HOST_SHOWS_CONNECTION_NOTICE="1"))
    assert probe.argv == CHAT
    assert chat.argv == [*CHAT, "--agent", "Socrates"]
    first, second = world.log().split("=== ")[1:]
    assert "env CLAUDE_CODE_CONFIG_PROBE=1\n" in first
    assert first.endswith("decision: config-probe\n")
    assert "env CLAUDE_CODE_HOST_SHOWS_CONNECTION_NOTICE=1\n" in second
    assert second.endswith(f"decision: new-chat-agent {request_id} Socrates\n")


@posix_only
def test_config_probe_never_takes_a_pending_request(world: World) -> None:
    """The Claude extension's config probe has the chat arguments; seen in real logs of
    2.1.332 on every window open. It runs unchanged and leaves the request to the chat."""
    request_id = world.publish("Socrates")
    probe = world.run(*CHAT, env=world.env(CLAUDE_CODE_CONFIG_PROBE="1"))
    assert probe.argv == CHAT
    assert (world.launches() / f"{request_id}.txt").exists()
    chat = world.run(*CHAT, env=world.env(CLAUDE_CODE_HOST_SHOWS_CONNECTION_NOTICE="1"))
    assert chat.argv == [*CHAT, "--agent", "Socrates"]
    assert decisions(world.log()) == ["config-probe", f"new-chat-agent {request_id} Socrates"]


@posix_only
def test_launch_folder_and_log_are_private(world: World) -> None:
    world.run(*CHAT)
    assert stat.S_IMODE(world.launches().stat().st_mode) == 0o700
    assert stat.S_IMODE((world.launches() / "wrapper.log").stat().st_mode) == 0o600


@posix_only
def test_log_past_half_a_megabyte_is_rotated(world: World) -> None:
    assert wrapper.LOG_LIMIT == 512 * 1024
    folder = world.launches()
    folder.mkdir(parents=True)
    old = "old\n" * (wrapper.LOG_LIMIT // 4 + 1)
    (folder / "wrapper.log").write_text(old, encoding="utf-8")
    (folder / "wrapper.log.1").write_text("older\n", encoding="utf-8")
    world.run(*CHAT)
    assert (folder / "wrapper.log.1").read_text(encoding="utf-8") == old
    assert decisions(world.log()) == ["new-chat-default"]
    world.run(*CHAT)
    assert decisions(world.log()) == ["new-chat-default", "new-chat-default"]
    assert sorted(p.name for p in folder.iterdir()) == ["wrapper.log", "wrapper.log.1"]


def test_log_rotated_by_another_wrapper_meanwhile_is_not_rotated_again(
        tmp_path: Path, monkeypatch) -> None:
    """Two wrappers see the same big log; the other one rotates it and writes a new log
    between this one's look at the size and its rename."""
    folder = tmp_path / "chatLaunches"
    folder.mkdir()
    log = folder / "wrapper.log"
    old = "old\n" * (wrapper.LOG_LIMIT // 4 + 1)
    log.write_text(old, encoding="utf-8")
    real_stat = os.stat
    looks = []

    def racing_stat(path, *args, **kwargs):
        result = real_stat(path, *args, **kwargs)
        if os.fspath(path) == str(log) and not looks:
            looks.append(result)
            os.replace(log, str(log) + ".1")  # the other wrapper rotates
            log.write_text("A block\n", encoding="utf-8")  # and writes its block
        return result

    monkeypatch.setattr(wrapper.os, "stat", racing_stat)
    os.close(wrapper.open_log(str(folder)))
    assert (folder / "wrapper.log.1").read_text(encoding="utf-8") == old
    assert log.read_text(encoding="utf-8") == "A block\n"


def test_log_block_escapes_values_that_are_not_unicode() -> None:
    started = datetime(2026, 11, 28, 15, 30, 0, 123456, tzinfo=timezone.utc)
    block = wrapper.log_block(started, "0123456789abcdef", "/w", ["claude", "a\udcffb"],
                              ["--agent", "X"], {"K": "v\nw"}, "new-chat-agent id X")
    lines = block.decode("utf-8").splitlines()
    assert lines[0] == f"=== 2026-11-28T15:30:00.123Z pid {os.getpid()} release 0123456789abcdef"
    assert lines[1:] == ["cwd: /w", "arg 0: claude", "arg 1: a\\udcffb", "arg 2 [+]: --agent",
                         "arg 3 [+]: X", "env K=v\\nw", "decision: new-chat-agent id X"]


# --- failures ------------------------------------------------------------------------


@posix_only
@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root ignores permissions")
@pytest.mark.parametrize("mode", [0o500, 0o000])
def test_broken_launch_folder_launches_unchanged(world: World, mode: int) -> None:
    request_id = world.publish()
    folder = world.launches()
    folder.chmod(mode)
    try:
        launch = world.run(*CHAT)
    finally:
        folder.chmod(0o700)
    assert launch.returncode == 0
    assert launch.argv == CHAT
    assert launch.stderr == ""
    assert (folder / f"{request_id}.txt").exists()
    assert not (folder / "wrapper.log").exists()


@posix_only
def test_stdout_holds_only_what_claude_writes(world: World) -> None:
    world.publish()
    launch = world.run(*CHAT, stdin='{"type": "user"}\n')
    assert launch.stdout.count("\n") == 1
    assert launch.claude["stdin"] == '{"type": "user"}\n'
    assert launch.stderr == ""


@posix_only
def test_exit_code_and_stdin_reach_claude(world: World) -> None:
    launch = world.run(*CHAT, env=world.env(FAKE_CLAUDE_EXIT="3"), stdin="hello\n")
    assert launch.returncode == 3
    assert launch.claude["stdin"] == "hello\n"


def test_failure_of_the_logic_launches_unchanged_and_is_logged(world: World, monkeypatch) -> None:
    world.publish()

    def broken(folder: str):
        raise RuntimeError("disk on fire\nreally")

    monkeypatch.setattr(wrapper, "claim_request", broken)
    args = [str(world.claude), *CHAT]
    assert wrapper.run(args, str(world.script), str(world.workspace), world.env()) == args
    assert decisions(world.log()) == ["wrapper-error RuntimeError: disk on fire\\nreally"]


def test_log_that_cannot_be_opened_stops_before_any_claim(world: World) -> None:
    request_id = world.publish()
    (world.launches() / "wrapper.log").mkdir()
    with pytest.raises(OSError):
        wrapper.run([str(world.claude), *CHAT], str(world.script), str(world.workspace), world.env())
    assert (world.launches() / f"{request_id}.txt").exists()


@posix_only
def test_missing_claude_is_reported_on_stderr(world: World) -> None:
    command = [sys.executable, "-I", "-S", str(world.script), str(world.root / "missing"), *CHAT]
    done = subprocess.run(command, cwd=world.workspace, env=world.env(), input="",
                          capture_output=True, text=True, timeout=60, encoding="utf-8")
    assert done.returncode == 127
    assert done.stdout == ""
    assert "cannot start" in done.stderr


# --- Windows launch ------------------------------------------------------------------


def launch_directly(world: World, final: list[str], original: list[str], child: bool,
                    **env: str) -> subprocess.CompletedProcess:
    """`launch(final, original, child)` run in a process of its own."""
    driver = textwrap.dedent(f"""
        import json, sys
        sys.path.insert(0, {str(world.script.parent)!r})
        import claude_wrapper
        claude_wrapper.launch(*json.loads(sys.argv[1]), child={child!r})
    """)
    return subprocess.run([sys.executable, "-I", "-S", "-c", driver, json.dumps([final, original])],
                          env=world.env(**env), input="line\n", capture_output=True,
                          text=True, timeout=60, encoding="utf-8")


@posix_only
def test_child_launch_passes_stdin_and_returns_the_exit_code(world: World) -> None:
    """The Windows branch (`child=True`) run here: a child with inherited streams."""
    args = [str(world.claude), "a b", "", 'say "hi" \\', "Кириллица"]
    done = launch_directly(world, args, args, True, FAKE_CLAUDE_EXIT="5")
    assert done.returncode == 5
    claude = json.loads(done.stdout)
    assert claude["argv"] == args[1:]
    assert claude["stdin"] == "line\n"
    assert done.stderr == ""


@posix_only
@pytest.mark.parametrize("child", [False, True], ids=["exec", "child"])
@pytest.mark.parametrize("word", ["a\x00b", "a\ud800b"], ids=["NUL", "lone surrogate"])
def test_arguments_that_cannot_start_fall_back_to_the_original(world: World, child: bool,
                                                                word: str) -> None:
    original = [str(world.claude), *CHAT]
    done = launch_directly(world, [*original, "--agent", word], original, child,
                           FAKE_CLAUDE_EXIT="4")
    assert done.returncode == 4
    assert json.loads(done.stdout)["argv"] == CHAT
    assert "starting unchanged" in done.stderr


@posix_only
@pytest.mark.parametrize("child", [False, True], ids=["exec", "child"])
def test_claude_that_cannot_start_either_way_exits_127(world: World, child: bool) -> None:
    original = [str(world.root / "missing"), *CHAT]
    done = launch_directly(world, [*original, "--agent", "X"], original, child)
    assert done.returncode == 127
    assert done.stdout == ""
    assert "starting unchanged" in done.stderr and "cannot start" in done.stderr


def test_child_that_started_is_not_started_again(monkeypatch) -> None:
    started: list[list[str]] = []

    class Child:
        def __init__(self, args, **kwargs):
            started.append(args)

        def wait(self):
            raise RuntimeError("lost the child")

    monkeypatch.setattr(wrapper.subprocess, "Popen", Child)
    with pytest.raises(RuntimeError):
        wrapper.launch(["claude", "--agent", "X"], ["claude"], child=True)
    assert started == [["claude", "--agent", "X"]]


def test_windows_child_starts_without_a_console_window(monkeypatch):
    """The extension starts the launcher hidden; the child `claude` gets CREATE_NO_WINDOW,
    or a console program would open a window of its own."""
    calls: list[dict] = []

    class Child:
        def __init__(self, args, **kwargs):
            calls.append(kwargs)

        def wait(self):
            return 0

    monkeypatch.setattr(wrapper.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    monkeypatch.setattr(wrapper.subprocess, "Popen", Child)
    with pytest.raises(SystemExit) as exit_info:
        wrapper.launch(["claude"], ["claude"], child=True)
    assert exit_info.value.code == 0
    assert calls == [{"creationflags": 0x08000000}]


# --- environment ---------------------------------------------------------------------


def env_of(lines: str) -> dict[str, str]:
    """An environment printed as `KEY=value` lines. On macOS, CoreFoundation writes
    `__CF_USER_TEXT_ENCODING` into the environment of every process that loads it, Python
    included; VS Code's own processes already carry it, so it is not compared."""
    env = dict(line.split("=", 1) for line in lines.splitlines())
    if sys.platform == "darwin":
        env.pop("__CF_USER_TEXT_ENCODING", None)
    return env


@posix_only
@pytest.mark.parametrize("locale", [{}, {"LANG": "C"}, {"LC_CTYPE": "C"}, {"LC_CTYPE": ""},
                                    {"LC_CTYPE": "POSIX", "LANG": "C"}],
                         ids=["no LANG", "LANG=C", "LC_CTYPE=C", "LC_CTYPE empty",
                              "LC_CTYPE=POSIX"])
@pytest.mark.parametrize("workspace", [True, False], ids=["workspace", "plain folder"])
def test_claude_gets_the_environment_the_launcher_got(world: World, locale: dict,
                                                       workspace: bool) -> None:
    """Python's C locale coercion (PEP 538) sets LC_CTYPE before the script runs; the
    launcher records the original LC_CTYPE, and the wrapper puts it back."""
    env = world.env(**locale)
    marker = f"set:{env['LC_CTYPE']}" if "LC_CTYPE" in env else ""
    cwd = world.workspace if workspace else world.root
    command = [sys.executable, "-I", "-S", str(world.script), "/usr/bin/env"]
    done = subprocess.run(command, cwd=cwd, env={**env, "DUET_WRAPPER_LC_CTYPE": marker},
                          input="", capture_output=True, text=True, timeout=60, encoding="utf-8")
    assert done.returncode == 0, done.stderr
    assert env_of(done.stdout) == env
    if workspace:
        assert env_of("\n".join(re.findall(r"^env (.*)$", world.log(), re.M))) == env


@posix_only
def test_without_the_launcher_marker_the_environment_is_left_as_python_has_it(
        world: World) -> None:
    env = world.env(LC_CTYPE="C.UTF-8")
    command = [sys.executable, "-I", "-S", str(world.script), "/usr/bin/env"]
    done = subprocess.run(command, cwd=world.workspace, env=env, input="",
                          capture_output=True, text=True, timeout=60, encoding="utf-8")
    assert env_of(done.stdout) == env


def test_no_server_module_imports_the_wrapper() -> None:
    """The wrapper is exempt from the one-process-runner check of `test_branches.py`
    because it is a program of its own, not part of the server."""
    backend = SOURCE.parent
    importers = [p.relative_to(backend).as_posix() for p in backend.rglob("*.py")
                 if ".venv" not in p.parts and "tests" not in p.parts and p != SOURCE
                 and re.search(r"^\s*(import|from)\s+claude_wrapper\b",
                               p.read_text(encoding="utf-8"), re.M)]
    assert importers == []
