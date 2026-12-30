"""What this process can see of the shared Duet installation."""

from __future__ import annotations

import os
from pathlib import Path

from duet.core import config
from duet.core.services.manifest import INDEX_FILENAME, MANIFEST_FILENAME


class AccessError(OSError):
    """The caller cannot see enough of the installation to proceed."""


def refuse(problems: dict[Path, str], *, scanning: bool = False) -> None:
    if not problems:
        return
    action = ("Scan incomplete. Duet did not replace the project registry."
              if scanning else "Duet stopped before running the command.")
    lines = [action, "These folders are unavailable:"]
    for path, reason in problems.items():
        lines.append(f"  - {path} — {reason}")
    lines.extend([
        "In a sandbox, use your client's permission tool to request read and list access "
        "to all blocked folders together. Request write access only where the operation needs it.",
        "If a drive is offline, reconnect it. Do not create empty replacements or remove roots from settings.",
        "If access is denied or unavailable, stop and tell the user which folders are blocked.",
    ])
    raise AccessError("\n".join(lines))


def check_folder(folder: Path, *, project: bool, problems: dict[Path, str]) -> None:
    """Try the actual reads. A mount point can be empty and permissions can hide its contents."""
    if not folder.is_absolute():
        problems[folder] = "expected an absolute path"
        return
    try:
        with os.scandir(folder) as entries:
            next(entries, None)
        if project:
            for name in (MANIFEST_FILENAME, INDEX_FILENAME):
                with (folder / name).open("rb") as stream:
                    stream.read(1)
    except OSError as error:
        problems[folder] = describe(folder, error)


def describe(folder: Path, error: OSError) -> str:
    path = Path(error.filename) if error.filename else folder
    what = f"{path.name}: " if path != folder else ""
    return what + (error.strerror or str(error))


def _local_file(path: Path, problems: dict[Path, str], *, update: bool = False) -> None:
    """A lock only needs to be created once. SQLite also writes beside its file."""
    folder = path.parent
    try:
        try:
            path.stat()
        except FileNotFoundError:
            parent = folder if folder.exists() else folder.parent
            if not os.access(parent, os.W_OK):
                problems[parent] = f"write access needed to create {path.name}"
            return
        if not os.access(path, os.R_OK):
            problems[folder] = f"read access needed for {path.name}"
        elif update and not (os.access(path, os.W_OK) and os.access(folder, os.W_OK)):
            problems[folder] = f"write access needed to update {path.name}"
    except OSError as error:
        problems[folder] = describe(folder, error)


def require_cli_access(data: Path, command: str) -> None:
    """Check every configured root before even opening the registry or taking a lock."""
    problems = {}
    check_folder(data, project=False, problems=problems)
    # Report known write requirements alongside missing roots. Actual
    # opens still decide: access can change between this check and use.
    if data not in problems:
        if command.startswith("ticket "):
            _local_file(data / ".locks" / "tickets.lock", problems)
        if command in ("project scan", "shell project assign-code"):
            _local_file(data / ".locks" / "project-scan.lock", problems)
            _local_file(config.get_db_path(), problems, update=True)
    try:
        roots = config.get_root_workspace_folders()
    except (OSError, config.ConfigError) as error:
        # The settings and machine files name the roots. Do not guess them
        # from a stale registry when the current list is out of reach.
        problems[config.get_duet_config_path()] = f"Cannot determine the project roots: {error}"
    else:
        for root in roots:
            check_folder(Path(root), project=True, problems=problems)
    refuse(problems)
