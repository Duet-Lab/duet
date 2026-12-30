"""Render only Duet's own examples in the caller's syntax, never edit user text."""

from contextvars import ContextVar

terminal = ContextVar("terminal", default=False)


def hint(original: str, command: str) -> str:
    return command if terminal.get() else original


def show(number: str) -> str:
    return hint(f'tickets(number="{number}")', f"duet ticket show {number}")


def reopen(number: str) -> str:
    return hint(f'move_ticket(ticket="{number}", to="work")', f"duet ticket move {number} --to work")


def initiative(code: str) -> str:
    return hint(f'new_ticket(name="...", ticket_type="initiative", code="{code}")',
                f'duet ticket create "Name" --type initiative --code {code}')


def edit() -> str:
    return hint("edit_ticket", "duet ticket edit")


def scan() -> str:
    return hint("scan", "duet project scan")


def ignore_local_commits(*, value: bool = False) -> str:
    return hint("ignore_local_commits=true" if value else "ignore_local_commits", "--ignore-local-commits")
