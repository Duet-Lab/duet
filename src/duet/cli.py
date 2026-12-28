"""The `duet` command.

Progress goes to stderr, the result to stdout: a sentence for a person, or one
JSON object with `--json`. A failure exits with 1 and says why; with `--json`,
stdout carries `{"error": "..."}`.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from duet import __version__, backend, host, vsix

STATE_TEXT = {
    "not_installed": "The backend is not installed. Run `duet backend deploy`.",
    "stopped": "The backend is installed ({installed}) and stopped. Run `duet backend start`.",
    "running": "The backend is running ({running}).",
    "restart_needed": "The backend runs {running}, but {installed} is installed. Run `duet backend restart`.",
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="duet", description="Run Duet on this computer.")
    parser.add_argument("--version", action="version", version=f"duet {__version__}")
    commands = parser.add_subparsers(dest="command", metavar="<command>")
    commands.add_parser("help", help="show this help")

    backend_parser = commands.add_parser("backend", help="deploy, start, stop, and check the Duet backend")
    actions = backend_parser.add_subparsers(dest="action", metavar="<action>", required=True)
    for name, text in (
        ("status", "whether the backend is installed and running, and which version"),
        ("start", "start the installed backend"),
        ("stop", "stop the running backend"),
        ("restart", "stop and start the backend without reinstalling it"),
        ("deploy", "install the backend from source, then start it and check that it runs"),
    ):
        action = actions.add_parser(name, help=text, description=text[0].upper() + text[1:] + ".")
        action.add_argument("--json", action="store_true", help="print the result as one JSON object")
        if name == "deploy":
            action.add_argument(
                "--source", type=Path, default=None,
                help="the backend folder to install (default: packages/backend of the clone duet runs from)",
            )
    host_parser = commands.add_parser("host", help="update Duet Host from this clone")
    host_actions = host_parser.add_subparsers(dest="action", metavar="<action>", required=True)
    update = host_actions.add_parser(
        "update", help="build Duet Host from this clone, replace the installed one, and start it",
        description="Build Duet Host from the clone duet runs from, replace the installed one, and start it.",
    )
    update.add_argument("--json", action="store_true", help="print the result as one JSON object")

    vsix_parser = commands.add_parser("vsix", help="update the VS Code extension from this clone")
    vsix_actions = vsix_parser.add_subparsers(dest="action", metavar="<action>", required=True)
    vsix_update = vsix_actions.add_parser(
        "update", help="build the extension from this clone and install it into every local VS Code-family editor",
        description="Build the extension from the clone duet runs from and install it into every local editor "
                    "of the VS Code family.",
    )
    vsix_update.add_argument("--json", action="store_true", help="print the result as one JSON object")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command in (None, "help"):
        parser.print_help()
        return 0
    if args.command == "host":
        return _host(args)
    if args.command == "vsix":
        return _vsix(args)
    return _backend(args)


def _say(line: str) -> None:
    print(line, file=sys.stderr, flush=True)


def _host(args: argparse.Namespace) -> int:
    try:
        result = host.update(_say)
    except Exception as error:  # Every failure keeps the contract: exit 1 and the reason.
        return _fail(args, error, host.HostError)
    print(json.dumps(result) if args.json else f"Duet Host {result['version']} runs from {result['path']}.")
    return 0


def _vsix(args: argparse.Namespace) -> int:
    try:
        result = vsix.update(_say)
    except Exception as error:  # Every failure keeps the contract: exit 1 and the reason.
        return _fail(args, error, vsix.VsixError)
    print(json.dumps(result) if args.json
          else f"Duet extension {result['version']} is installed into {', '.join(result['editors'])}.")
    return 0


def _fail(args: argparse.Namespace, error: Exception, expected: type) -> int:
    reason = str(error) if isinstance(error, expected) else f"{type(error).__name__}: {error}"
    if args.json:
        print(json.dumps({"error": reason}))
    else:
        print(f"Error: {reason}", file=sys.stderr)
    return 1


def _backend(args: argparse.Namespace) -> int:
    say = _say
    try:
        place = backend.locate()
        if args.action == "deploy":
            result = backend.deploy(place, args.source or backend.default_source(), say)
        elif args.action == "start":
            result = backend.start(place, say)
        elif args.action == "stop":
            result = backend.stop(place, say)
        elif args.action == "restart":
            result = backend.restart(place, say)
        else:
            result = backend.status(place)
    except Exception as error:  # Every failure keeps the contract: exit 1 and the reason.
        return _fail(args, error, backend.BackendError)
    if args.json:
        print(json.dumps(result))
    else:
        running = result["running"]["version"] if result["running"] else None
        print(STATE_TEXT[result["state"]].format(installed=result["installed"], running=running))
    return 0
