"""Ticket operations shared by the MCP tools and the extension.

A ticket is a folder named `<number>_<Name>` under a workspace's `work/`,
`backlog/`, or `archive/` directory. Its metadata (ticket type, parent, dates) lives
in the YAML frontmatter of its `INDEX.md`.

Six operations are exposed, each a single call:

- `tickets`: list a workspace's tickets.
- `new_ticket`: allocate a number, create the folder, write the frontmatter.
- `move_ticket`: move a ticket between work, backlog, and archive; a ticket
  with a branch is closed or shelved only once the branch is ready.
- `edit_ticket`: change a ticket's name, parent, icon, description, routine type,
  or additional workspaces.
- `add_worktree`: give a ticket in work its branch and worktree in one repo.
- `prepare_ticket`: make a ticket's folder ready to work in: create its notepad if missing.

These operations own the ticket's name and its frontmatter. The name lives
in the folder name and in the title heading of `INDEX.md`, and a rename
changes both. Everything else below the frontmatter belongs to whoever writes
the ticket and is never modified.

The operations take a `TicketEnv` as their first argument: the registered
workspaces, the current date, and `DuetData/repos`. They have no hidden
dependencies. Each returns Markdown for the
caller to display and raises `TicketError` when it can't proceed. `run` wraps
both outcomes in a `Result`, so callers never infer failure from the text.

Failure contract: an error means nothing changed. Write operations validate
everything first, write `INDEX.md` atomically, publish a new ticket's folder
whole, in one rename, and roll back a folder move if the write that follows it
fails. There are two exceptions, and in
both the error message describes the exact state left on disk: a failed
rollback, and a failure while a ticket's worktrees are being removed, which
can't be undone (`branches.py`).
"""

from __future__ import annotations

import difflib
import inspect
import types
import typing
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from duet.core import hints
from duet.core.services.resolve_paths import WorkspaceRef
from duet.core.services.tickets.branches import add_worktree, move_ticket
from duet.core.services.tickets.model import TicketEnv, TicketError, collect_affected
from duet.core.services.tickets.views import tickets
from duet.core.services.tickets.writes import edit_ticket, new_ticket, prepare_ticket

__all__ = ["ACTIONS", "Result", "TicketEnv", "TicketError", "argument_names",
           "check_arguments", "run"]

ACTIONS = {"tickets": tickets, "new_ticket": new_ticket,
           "move_ticket": move_ticket, "edit_ticket": edit_ticket,
           "add_worktree": add_worktree, "prepare_ticket": prepare_ticket}

def _misplaced_argument_hint(action: str, key: str) -> str | None:
    move = hints.hint("move_ticket", "duet ticket move")
    if (action, key) == ("edit_ticket", "status"):
        return f"To close, reopen, or shelve a ticket, use `{move}`."
    if (action, key) in (("edit_ticket", "shelf"), ("edit_ticket", "to")):
        return f"To move a ticket to another shelf, use `{move}`."
    return _MISPLACED_ARGUMENTS.get((action, key))


# Arguments callers reach for that belong to a different tool or retired ontology.
_MISPLACED_ARGUMENTS = {
    ("edit_ticket", "additional_workspaces"): "The argument is now called `additional_projects`.",
    ("new_ticket", "number"): "The number is allocated for you; leave it out.",
    ("new_ticket", "workspace"): "The argument is now called `project`.",
    ("new_ticket", "additional_workspaces"): "The argument is now called `additional_projects`.",
    ("tickets", "workspace"): "The argument is now called `project`.",
    ("move_ticket", "shelf"): "The destination is called `to`.",
    ("add_worktree", "repos"): "One call makes one worktree; call it once per repo.",
    ("add_worktree", "name"): "The branch name is called `branch`.",
}


@dataclass
class Result:
    """The outcome of an operation: the text to show and whether it failed.

    Callers branch on `is_error`, never on the text. A batch that succeeded
    for at least one ticket is not an error, even if some tickets failed.
    """

    text: str
    is_error: bool = False
    # The tickets the operation looked up, created, moved, or edited, as data:
    # `{number, name, shelf, folder, owner, additional_workspaces, branch, worktrees,
    # parked}` each, where `owner` is the owner workspace's folder,
    # `additional_workspaces` its own stored list (or None),
    # `worktrees` is `[{repo, path}]` and `parked` is `{repo: branch}`. Empty
    # for listings and for failures.
    tickets: list[dict] = field(default_factory=list)


def argument_names(action: str) -> list[str]:
    """The arguments a caller may pass to an operation."""
    return list(inspect.signature(ACTIONS[action]).parameters)[1:]  # After the env.


def check_arguments(action: str, arguments: dict) -> None:
    """Reject unknown arguments and wrong types before anything runs.

    An unknown argument must never be dropped: a misspelled `shelf` would
    silently fall back to its default, and the operation would then do
    something the caller didn't ask for. Both entry points, MCP and REST, go
    through this, so they refuse the same requests with the same message.
    """
    allowed = argument_names(action)
    for name in arguments:
        if name in allowed:
            continue
        close = difflib.get_close_matches(name, allowed, n=1)
        hint = _misplaced_argument_hint(action, name) or (
            f"Did you mean `{close[0]}`?" if close else "")
        raise TicketError(
            f"`{action}` has no argument `{name}`. {hint + ' ' if hint else ''}Its arguments "
            f"are: {', '.join(allowed)}. Nothing was changed.")
    type_hints = typing.get_type_hints(ACTIONS[action])
    for name, value in arguments.items():
        if not _has_type(value, type_hints[name]):
            raise TicketError(f"`{name}` must be {_describe_type(type_hints[name])}; got "
                              f"{type(value).__name__}. Nothing was changed.")
    if "additional_projects" in arguments:
        check_project_argument(arguments["additional_projects"])
    signature = inspect.signature(ACTIONS[action])
    missing = [name for name in allowed
               if signature.parameters[name].default is inspect.Parameter.empty
               and name not in arguments]
    if missing:
        raise TicketError(f"`{action}` requires `{missing[0]}`. Nothing was changed.")


def check_project_argument(value: object) -> None:
    """Check raw JSON before FastMCP can coerce strings to lists or null."""
    if value is None or value == "":
        return
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise TicketError('Pass an array of project addresses or "" to remove the field.')


check_workspace_argument = check_project_argument


def _has_type(value, hint) -> bool:
    if typing.get_origin(hint) in (typing.Union, types.UnionType):
        return any(_has_type(value, option) for option in typing.get_args(hint))
    if typing.get_origin(hint) is list:
        return isinstance(value, list) and all(isinstance(item, str) for item in value)
    if typing.get_origin(hint) is dict:
        return isinstance(value, dict) and all(
            isinstance(key, str) and isinstance(item, str) for key, item in value.items())
    if hint is type(None):
        return value is None
    if hint is bool:
        return isinstance(value, bool)
    return isinstance(value, hint)


def _describe_type(hint) -> str:
    if typing.get_origin(hint) in (typing.Union, types.UnionType):
        options = [_describe_type(o) for o in typing.get_args(hint) if o is not type(None)]
        return " or ".join(options)
    if typing.get_origin(hint) is list:
        return "a list of strings"
    if typing.get_origin(hint) is dict:
        return "an object with string values"
    return {str: "a string", bool: "true or false"}.get(hint, hint.__name__)


def run(action: str, registry: list[WorkspaceRef], today: date, /, *,
        repos: Path | None = None, **arguments) -> Result:
    """Run an operation. Failures are returned as an error `Result`, not raised.

    `repos` is `DuetData/repos`; only the branch operations and the branch
    blocks of the answers need it.
    """
    try:
        check_arguments(action, arguments)
        with collect_affected() as affected:
            text = ACTIONS[action](TicketEnv(registry, today, repos), **arguments)
        return Result(text, tickets=affected)
    except TicketError as error:
        return Result(f"Error: {error}", is_error=True)
    except OSError as error:
        if action == "tickets":
            return Result(f"Error: could not read tickets: {error}", is_error=True)
        # Every expected filesystem failure is handled where it happens, so this is
        # a safety net: say plainly that the outcome is unknown.
        return Result(f"Error: unexpected filesystem failure: {error}. The ticket may be "
                      f"partially updated; check it with `{hints.hint('tickets(number=...)', 'duet ticket show NUMBER')}` before "
                      f"retrying.", is_error=True)
