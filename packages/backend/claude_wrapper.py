"""Duet's wrapper around every `claude` launch of the Claude Code extension for VS Code.

The extension starts the program named in the VS Code setting
`claudeCode.claudeProcessWrapper` in place of `claude`, with the bundled `claude` binary
as the first argument. Duet Host points that setting at a launcher in `DuetData/bin/`,
and the launcher runs this script with the DuetData venv Python:

    python -I -S DuetData/bin/claude-wrapper-releases/<release id>/claude_wrapper.py \\
        <claude binary> <claude arguments...>

The script adds `--agent <name>` to two kinds of launch in a Duet workspace window:
- a new chat opened by an agent tile in the Claude card of the Duet extension's chat chooser
  (`duet.chats.open`): the tile publishes
  a launch request in `DuetData/workspaces/<workspace name>/chatLaunches/` just before it
  opens the tab, and the first new chat to rename that request to `_<id>.txt` takes its
  agent;
- a resumed chat (`--resume <session id>`): the agent the session first ran with, read
  from the session history.
The card's plain chat («Обычный чат без агента») publishes a request with no `agent:` line
in the same way: the new chat that takes it launches unchanged and answers
`result: no-agent`, so that the plain tab claims a request of its own and never the one of
a tile pressed right after it.
Every other launch runs unchanged. Every launch in a workspace window gets a block in
`chatLaunches/wrapper.log`: its arguments, its whole environment and the decision.

The script runs in place of `claude` on every launch in every window, so it must never
break one: any failure of its own logic launches `claude` unchanged, and nothing is ever
written to stdout, which carries the stream-json protocol to the extension.

It is copied alone into a release folder and run with `-I -S`, so it uses the standard
library only, imports no backend module and supports Python 3.10 and later. The launch
request protocol is shared with the extension: see `packages/extension/spec/COMPONENT.md`,
"Agent chats (DUE069)".
"""

import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone

# Number of the launch request protocol: the request format, its renames and the
# `result:` lines. The extension and Host carry the same number.
PROTOCOL = 1

# Only the start of a workspace's `INDEX.md` is read, as the extension reads it.
HEAD_BYTES = 8192

# Past this size `wrapper.log` becomes `wrapper.log.1` (the previous `.1` is deleted)
# before the next block: at most two files of about half a megabyte, so the recent
# history stays and nothing piles up that nobody cleans.
LOG_LIMIT = 512 * 1024

LOG_NAME = "wrapper.log"

# Environment variable the Claude extension sets on a service launch that has the chat
# arguments but is not a chat.
CONFIG_PROBE = "CLAUDE_CODE_CONFIG_PROBE"

# Set by the POSIX launcher to the LC_CTYPE it was started with: empty when LC_CTYPE was
# unset, `set:<value>` when it was set. Python's C locale coercion (PEP 538), which `-I`
# keeps on, rewrites LC_CTYPE before the script runs; the marker lets the script give
# `claude` the environment the launcher got.
LC_CTYPE_MARKER = "DUET_WRAPPER_LC_CTYPE"

# A pending request: `<deadline YYYYMMDDHHmmss UTC>_<8 hex>.txt`.
PENDING_RE = re.compile(r"(\d{14})_([0-9a-f]{8})\.txt")

SESSION_ID_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")

# JavaScript's `\s` and `String.prototype.trim()` set. Python's `str.strip()` and
# `re`'s `\s` differ from it both ways (they take `\x1c`-`\x1f` and `\x85`, and leave
# `\ufeff`), so the workspace name rule uses this set explicitly to read every name
# exactly as the extension does.
JS_SPACE = ("\t\n\x0b\x0c\r \u00a0\u1680" + "".join(chr(c) for c in range(0x2000, 0x200B))
            + "\u2028\u2029\u202f\u205f\u3000\ufeff")
_S = r"[\t\n\x0b\x0c\r \u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff]"
# JavaScript's `.`: anything but a line terminator.
_DOT = r"[^\n\r\u2028\u2029]"

_NAME_LINE_RE = re.compile(rf"name{_S}*:({_DOT}*)")
_COMMENT_RE = re.compile(rf"{_S}+#{_DOT}*\Z")
_QUOTED_RE = re.compile(rf"\A([\"'`])({_DOT}*)\1\Z")


# --- workspace -----------------------------------------------------------------------


def js_trim(text: str) -> str:
    return text.strip(JS_SPACE)


def frontmatter_value(raw: str) -> str | None:
    """The value of a one-line frontmatter field, as the extension's `frontmatterValue`.

    A trailing ` # comment` and one pair of surrounding quotes are dropped; an empty
    value, `null` and `~` are no value.
    """
    value = js_trim(raw)
    value = js_trim(_COMMENT_RE.sub("", value, count=1))
    value = js_trim(_QUOTED_RE.sub(r"\2", value, count=1))
    return None if value in ("", "null", "~") else value


def workspace_name_from_head(head: str) -> str | None:
    """`name` from the frontmatter at the start of an `INDEX.md`, as the extension's
    `parseWorkspaceFrontmatter` and `readWorkspaceManifest` read it.

    Top-level keys only: an indented line belongs to a value above it. The last `name`
    wins.
    """
    if head.startswith("\ufeff"):
        head = head[1:]
    lines = re.split(r"\r?\n", head)
    if lines[0] != "---":
        return None
    name = None
    for line in lines[1:]:
        if line == "---":
            break
        match = _NAME_LINE_RE.fullmatch(line)
        if match:
            name = frontmatter_value(match.group(1))
    name = js_trim(name) if name is not None else ""
    return name or None


def _no_constant(token: str):
    raise ValueError(f"{token} is not JSON")


def read_workspace_name(folder: str) -> str | None:
    """The name of the Duet workspace in `folder`, or None when it is not one.

    The folder is a workspace when its `context.json` is a JSON object with a numeric
    `version`; the name is the `name` field of its `INDEX.md` frontmatter.
    """
    try:
        with open(os.path.join(folder, "context.json"), "rb") as file:
            data = json.loads(file.read().decode("utf-8", "replace"),
                              parse_constant=_no_constant)
    except (OSError, ValueError, RecursionError):
        return None
    version = data.get("version") if isinstance(data, dict) else None
    if isinstance(version, bool) or not isinstance(version, (int, float)):
        return None
    try:
        with open(os.path.join(folder, "INDEX.md"), "rb") as file:
            head = file.read(HEAD_BYTES)
    except OSError:
        return None
    # A multi-byte character cut at the end of the head becomes U+FFFD, as in Node.
    return workspace_name_from_head(head.decode("utf-8", "replace"))


def is_launch_folder_name(name: str) -> bool:
    """Whether a workspace name can name its folder under `DuetData/workspaces/`, by the
    extension's `launchFolderNameProblem`: not empty, not a dot folder, no path
    separator, no leading dot, no control character."""
    return not (name in ("", ".", "..") or "/" in name or "\\" in name
                or name.startswith(".") or has_control(name))


def duet_data_of(script: str) -> str | None:
    """DuetData of a script that runs from `DuetData/bin/claude-wrapper-releases/<id>/`."""
    releases = os.path.dirname(os.path.dirname(script))
    bin_folder = os.path.dirname(releases)
    if (os.path.basename(releases) != "claude-wrapper-releases"
            or os.path.basename(bin_folder) != "bin"):
        return None
    return os.path.dirname(bin_folder)


# --- arguments -----------------------------------------------------------------------


def has_agent(args: list[str]) -> bool:
    return any(word == "--agent" or word.startswith("--agent=") for word in args)


def is_chat(args: list[str]) -> bool:
    return any(args[i] == "--input-format" and args[i + 1] == "stream-json"
               for i in range(len(args) - 1))


def resumed_session(args: list[str]) -> tuple[bool, str | None]:
    """Whether the launch resumes a session, and its id when the id is a UUID."""
    for i, word in enumerate(args):
        if word.startswith("--resume="):
            value = word[len("--resume="):]
        elif word == "--resume":
            value = args[i + 1] if i + 1 < len(args) else ""
        else:
            continue
        return True, value if SESSION_ID_RE.fullmatch(value) else None
    return False, None


# --- session history -----------------------------------------------------------------


def usable_agent(name: str) -> bool:
    """Whether a session agent can be passed to `claude`: not empty, no control character
    (NUL among them), and encodable as an argument."""
    if not name or has_control(name):
        return False
    try:
        os.fsencode(name)
    except UnicodeError:
        return False
    return True


def claude_config_dir(env) -> str:
    """`${CLAUDE_CONFIG_DIR:-~/.claude}`."""
    return env.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")


def session_agent(config_dir: str, session_id: str) -> str | None:
    """The agent a session first ran with: `agentSetting` of the first `agent-setting`
    record in `projects/*/<session id>.jsonl`, or None when that record's name cannot be
    passed to `claude`.

    The file is read line by line: a history can be long, and the record is near its
    start. A fork's history begins with the records of the session it was forked from,
    so a fork resumes with the original's agent.
    """
    projects = os.path.join(config_dir, "projects")
    try:
        folders = sorted(os.listdir(projects))
    except OSError:
        return None
    for folder in folders:
        try:
            file = open(os.path.join(projects, folder, session_id + ".jsonl"), "rb")
        except OSError:
            continue
        with file:
            for line in file:
                if b"agent-setting" not in line:
                    continue
                try:
                    record = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if (isinstance(record, dict) and record.get("type") == "agent-setting"
                        and isinstance(record.get("agentSetting"), str)
                        and record["agentSetting"]):
                    agent = record["agentSetting"]
                    return agent if usable_agent(agent) else None
    return None


# --- launch requests -----------------------------------------------------------------


class RequestError(Exception):
    """A taken request that cannot be served; the message goes to its `result:` line."""


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso_ms(moment: datetime) -> str:
    """ISO 8601 UTC with milliseconds: `2026-11-28T15:30:00.123Z`."""
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"


def deadline_of(moment: datetime) -> str:
    """The `YYYYMMDDHHmmss` form of a request deadline."""
    return moment.strftime("%Y%m%d%H%M%S")


def has_control(text: str) -> bool:
    return any(ch < " " or "\x7f" <= ch <= "\x9f" for ch in text)


def request_fields(text: str) -> dict[str, str]:
    """`key: value` lines; the first line of a key wins."""
    fields: dict[str, str] = {}
    for line in text.split("\n"):
        key, colon, value = line.partition(":")
        if colon:
            fields.setdefault(js_trim(key), js_trim(value))
    return fields


def request_agent(data: bytes) -> str | None:
    """The agent of a request, checked against the wrapper's protocol; None for a request
    of the plain chat, which has no `agent:` line. A line that is there but empty is an
    error, as is a name with a control character."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise RequestError("request is not UTF-8") from None
    fields = request_fields(text)
    protocol = fields.get("protocol")
    if protocol is None:
        raise RequestError(f"protocol missing, wrapper protocol {PROTOCOL}")
    if protocol != str(PROTOCOL):
        raise RequestError(f"protocol {protocol} unsupported, wrapper protocol {PROTOCOL}")
    agent = fields.get("agent")
    if agent is None:
        return None
    if not agent:
        raise RequestError("agent empty")
    if has_control(agent):
        raise RequestError("agent name has control characters")
    return agent


def claim_request(folder: str) -> tuple[str, str] | None:
    """Take the pending request with the earliest deadline that has not passed.

    The rename to `_<id>.txt` succeeds for one process only; a request another process
    renamed first (a wrapper took it, the button expired it) is skipped. An expired
    request is left as it is.
    """
    names = sorted(name for name in os.listdir(folder) if PENDING_RE.fullmatch(name))
    for name in names:
        if deadline_of(utc_now()) > name[:14]:
            continue
        source = os.path.join(folder, name)
        taken = os.path.join(folder, "_" + name)
        try:
            os.rename(source, taken)
        except OSError:
            if os.path.lexists(source):
                raise
            continue
        return name[:-len(".txt")], taken
    return None


def append(path: str, text: str) -> None:
    """Append to an existing file; never creates one."""
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | getattr(os, "O_BINARY", 0))
    try:
        os.write(fd, text.encode("utf-8"))
    finally:
        os.close(fd)


def serve_request(request_id: str, path: str) -> tuple[list[str], str]:
    """Record the claim in the taken request and answer it.

    Only the claim line and one `result:` line are written: `agent-added` with the
    request's agent, `no-agent` for a request with no `agent:` line (the plain chat,
    launched unchanged), or `error <reason>`. The arguments and the environment go to
    the log.
    """
    try:
        with open(path, "rb") as file:
            data = file.read()
    except OSError as error:
        data, read_error = None, error
    separator = "" if data is None or data == b"" or data.endswith(b"\n") else "\n"
    try:
        append(path, f"{separator}--- taken {iso_ms(utc_now())} pid {os.getpid()}\n")
    except OSError as error:
        return [], f"new-chat-error {request_id} cannot write the request: {error}"
    try:
        if data is None:
            raise RequestError(f"cannot read the request: {read_error}")
        agent = request_agent(data)
    except RequestError as error:
        reason = str(error)
    except Exception as error:  # the request's own failure must still get its answer
        reason = describe(error)
    else:
        result = "agent-added" if agent is not None else "no-agent"
        try:
            append(path, f"result: {result}\n")
        except OSError as error:
            return [], f"new-chat-error {request_id} cannot write the result: {error}"
        if agent is None:
            return [], f"new-chat-plain {request_id}"
        return ["--agent", agent], f"new-chat-agent {request_id} {agent}"
    try:
        append(path, f"result: error {one_line(reason)}\n")
    except OSError:
        pass
    return [], f"new-chat-error {request_id} {reason}"


# --- decision ------------------------------------------------------------------------


def decide(args: list[str], folder: str, env) -> tuple[list[str], str]:
    """The words to append to the launch and the decision for the log."""
    if has_agent(args):
        return [], "already-agent"
    if not is_chat(args):
        return [], "not-chat"
    if CONFIG_PROBE in env:
        # The Claude extension marks its service launches that only read cloud sessions
        # (2.1.332: on every window open); they look like a chat but must not take a
        # request.
        return [], "config-probe"
    resumed, session_id = resumed_session(args)
    if resumed:
        agent = session_agent(claude_config_dir(env), session_id) if session_id else None
        if agent:
            return ["--agent", agent], f"resume-agent {agent}"
        return [], "resume-no-agent"
    claim = claim_request(folder)
    if claim is None:
        return [], "new-chat-default"
    return serve_request(*claim)


# --- log -----------------------------------------------------------------------------


def describe(error: BaseException) -> str:
    return f"{type(error).__name__}: {error}"


def one_line(text: str) -> str:
    return text.replace("\r", "\\r").replace("\n", "\\n")


def open_log(folder: str) -> int:
    """Open `wrapper.log` for appending; create the launch folder (700) and the log (600)
    when they are missing, and rotate a log past `LOG_LIMIT` to `wrapper.log.1`."""
    os.makedirs(os.path.dirname(folder), exist_ok=True)
    try:
        os.mkdir(folder, 0o700)
        os.chmod(folder, 0o700)
    except FileExistsError:
        pass
    path = os.path.join(folder, LOG_NAME)
    try:
        seen = os.stat(path)
        if seen.st_size > LOG_LIMIT:
            # Another wrapper may have rotated the log since the first look and started
            # a new one; renaming that one would put a nearly empty log over `.1`.
            now = os.stat(path)
            if now.st_size > LOG_LIMIT and (now.st_dev, now.st_ino) == (seen.st_dev, seen.st_ino):
                os.replace(path, path + ".1")
    except OSError:
        pass  # missing, or another wrapper rotated it first
    return os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0),
                   0o600)


def log_block(started: datetime, release: str, cwd: str, args: list[str], added: list[str],
              env, decision: str) -> bytes:
    lines = [f"=== {iso_ms(started)} pid {os.getpid()} release {release}", f"cwd: {cwd}"]
    for i, word in enumerate(args + added):
        mark = " [+]" if i >= len(args) else ""
        lines.append(f"arg {i}{mark}: {word}")
    for key in sorted(env):
        lines.append(f"env {key}={env[key]}")
    lines.append(f"decision: {decision}")
    text = "".join(one_line(line) + "\n" for line in lines)
    # A value that is not valid Unicode (a POSIX environment can hold any bytes) is
    # written escaped rather than failing the block.
    return text.encode("utf-8", "backslashreplace")


# --- launch --------------------------------------------------------------------------


def run(args: list[str], script: str, cwd: str, env) -> list[str]:
    """Decide, log and return the arguments to launch."""
    started = utc_now()
    duet_data = duet_data_of(script)
    if duet_data is None:
        return args
    name = read_workspace_name(cwd)
    if name is None or not is_launch_folder_name(name):
        return args  # not a Duet workspace window, or no launch folder: no log
    folder = os.path.join(duet_data, "workspaces", name, "chatLaunches")
    log = open_log(folder)
    try:
        try:
            added, decision = decide(args, folder, env)
        except Exception as error:
            added, decision = [], f"wrapper-error {describe(error)}"
        block = log_block(started, os.path.basename(os.path.dirname(script)), cwd, args,
                          added, env, decision)
        try:
            os.write(log, block)
        except OSError:
            pass  # a claimed request is served even when its log block is lost
    finally:
        os.close(log)
    return args + added


def restore_lc_ctype(env) -> None:
    """Undo Python's C locale coercion with the launcher's record of LC_CTYPE, and drop
    the record. Without the record the environment is left as it is."""
    if LC_CTYPE_MARKER not in env:
        return
    marker = env.pop(LC_CTYPE_MARKER)
    if marker.startswith("set:"):
        env["LC_CTYPE"] = marker[len("set:"):]
    else:
        env.pop("LC_CTYPE", None)


def start(args: list[str], child: bool) -> subprocess.Popen:
    """Start `claude` with `args`: in place of this process (does not return), or as a
    child. Raises when it cannot start."""
    if not child:
        os.execvp(args[0], args)
    # The child gets this process's standard streams, working folder and environment.
    # The extension starts the launcher hidden (Node windowsHide); CREATE_NO_WINDOW keeps
    # the console program `claude` from getting a console window of its own.
    return subprocess.Popen(args, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def launch(final: list[str], original: list[str], child: bool = os.name == "nt") -> None:
    """Start `claude` with `final`; never returns.

    POSIX: the process becomes `claude` (same process, same stdin and stdout). Windows
    has no such replacement (`os.execv` there starts a new process and ends this one,
    and the extension would see its program exit), so `claude` runs as a child with the
    inherited standard streams and this process exits with its exit code; the
    launcher's job object ends the tree when the tab closes.

    When `final` cannot start (a word the system cannot pass, say), `original` is
    started instead: the wrapper never breaks a launch. A child that has started is
    never started again.
    """
    if not original:
        sys.stderr.write("claude_wrapper: no program to launch\n")
        sys.exit(2)
    process = None
    if final != original:
        try:
            process = start(final, child)
        except Exception as error:  # any failure, not only OSError, falls back
            sys.stderr.write(f"claude_wrapper: cannot start with the added arguments "
                             f"({describe(error)}), starting unchanged\n")
    if process is None:
        try:
            process = start(original, child)
        except Exception as error:
            sys.stderr.write(f"claude_wrapper: cannot start {original[0]}: {error}\n")
            sys.exit(127)
    sys.exit(process.wait())  # only a child gets here


def main() -> None:
    args = sys.argv[1:]
    try:
        restore_lc_ctype(os.environ)
    except Exception:
        pass  # the wrapper never breaks a launch
    try:
        final = run(args, os.path.abspath(__file__), os.getcwd(), os.environ)
    except Exception:
        final = args  # the wrapper never breaks a launch
    launch(final, args)


if __name__ == "__main__":
    main()
