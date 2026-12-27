"""Read a project or bundle's change files and tell the version of each deployed entity.

A change file is ``<bundle>/changeset/YYYY/MM/DD/HHMM_Name.md`` (or
``<project>/instructions/changeset/YYYY/MM/DD/HHMM_Name.md``).
Its frontmatter gives the ``timezone`` of the time in the path and ``affects``,
the logical names of the entities it changed: ``agents/<agent>``,
``modules/<module>``, ``skills/<skill>`` or ``skills/<skill>/<module>``. An
entity's version is the path of the last change file that affects it.

Any invalid change file raises AgentDeployError.
"""

from __future__ import annotations

import os
import re
import stat
import unicodedata
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from .agent_templates import AgentDeployError, frontmatter

CHANGESET_DIR = "instructions/changeset"
BUNDLE_CHANGESET_DIR = "changeset"

# Files that the OS or Drive may leave in any folder. Dotfiles are skipped too.
_SERVICE_FILES = frozenset({"Icon\r", "desktop.ini", "Thumbs.db"})

_PATH_RE = re.compile(
    r"([0-9]{4})/([0-9]{2})/([0-9]{2})/([0-9]{2})([0-9]{2})_[A-Z][A-Za-z0-9]*\.md"
)


class Versions:
    """The version of each entity that the change files name."""

    def __init__(self) -> None:
        self._latest: dict[tuple[str, str], tuple[float, str]] = {}

    def add(self, kind: str, name: str, created: float, version: str) -> None:
        # Change files created at the same time are ordered by path.
        key = _key(kind, name)
        self._latest[key] = max(self._latest.get(key, (created, version)), (created, version))

    def merge(self, other: "Versions") -> "Versions":
        for key, value in other._latest.items():
            self._latest[key] = max(self._latest.get(key, value), value)
        return self

    def agent(self, name: str) -> str | None:
        return self._get("agents", name)

    def module(self, name: str) -> str | None:
        """The version of a skill-module."""
        return self._get("modules", name)

    def skill(self, name: str) -> str | None:
        """The version of a skill, its modules included."""
        return self._get("skills", name)

    def _get(self, kind: str, name: str) -> str | None:
        latest = self._latest.get(_key(kind, name))
        return latest[1] if latest else None


def read_versions(project_folder: Path, project_name: str) -> Versions:
    """Read and check every change file of a project (`<project>/instructions/changeset`)."""
    root = project_folder / CHANGESET_DIR
    root_ref = f"@{project_name}/{CHANGESET_DIR}"
    return read_changeset_dir(root, root_ref)


def read_bundle_versions(bundle_folder: Path, bundle_ref: str) -> Versions:
    """Read and check every change file of an instruction bundle (`<bundle>/changeset`)."""
    root = bundle_folder / BUNDLE_CHANGESET_DIR
    root_ref = f"{bundle_ref.rstrip('/')}/{BUNDLE_CHANGESET_DIR}"
    return read_changeset_dir(root, root_ref)


def read_changeset_dir(root: Path, root_ref: str) -> Versions:
    """Read and check every change file under `root`. No folder, no versions."""
    versions = Versions()
    for path in _change_files(root, root_ref):
        rel = path.relative_to(root).as_posix()
        ref = f"{root_ref}/{rel}"
        match = _PATH_RE.fullmatch(rel)
        if not match:
            raise AgentDeployError(ref, "expected a change file at YYYY/MM/DD/HHMM_Name.md, with Name in CamelCase")
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise AgentDeployError(ref, f"cannot read the change file: {exc}") from exc
        meta, _ = frontmatter(text, ref)
        created = _created([int(part) for part in match.groups()], meta.get("timezone"), ref)
        for kind, name in _affects(meta.get("affects"), ref):
            versions.add(kind, name, created, rel.removesuffix(".md"))
    return versions


def _key(kind: str, name: str) -> tuple[str, str]:
    return kind, unicodedata.normalize("NFC", name).casefold()


def _change_files(root: Path, root_ref: str) -> list[Path]:
    """Every file under `root` except service files. A symlink or an unreadable
    folder is an error, because change files behind it would be missed."""

    def fail(exc: OSError) -> None:
        raise exc

    files: list[Path] = []
    try:
        try:
            mode = root.lstat().st_mode
        except FileNotFoundError:
            return files
        if not stat.S_ISDIR(mode):
            raise AgentDeployError(root_ref, "expected a directory, not a file or symlink")
        for folder, dirs, names in os.walk(root, onerror=fail):
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            names = [n for n in names if not n.startswith(".") and n not in _SERVICE_FILES]
            for path in (Path(folder, n) for n in [*dirs, *names]):
                if path.is_symlink():
                    ref = f"{root_ref}/{path.relative_to(root).as_posix()}"
                    raise AgentDeployError(ref, "symlinks in a changeset are not supported")
            files += [Path(folder, n) for n in names]
    except OSError as exc:
        raise AgentDeployError(root_ref, f"cannot read the changeset: {exc}") from exc
    return sorted(files)


def _created(parts: list[int], timezone: object, ref: str) -> float:
    """The moment in the path, so that files from different time zones compare."""
    # A full name has a slash. `MST` would load too, but it doesn't name a place.
    if not isinstance(timezone, str) or "/" not in timezone:
        raise AgentDeployError(ref, "'timezone' must be a full time zone name such as America/Vancouver")
    try:
        zone = ZoneInfo(timezone)
    except (KeyError, ValueError, OSError) as exc:
        raise AgentDeployError(ref, f"unknown 'timezone' {timezone!r}") from exc
    try:
        return datetime(*parts, tzinfo=zone).timestamp()
    except (ValueError, OverflowError) as exc:
        raise AgentDeployError(ref, f"invalid date or time in the path: {exc}") from exc


def _affects(value: object, ref: str) -> list[tuple[str, str]]:
    """`(kind, name)` of each affected entity; a legacy `skills/<skill>/<module>` counts as both.

    A name that matches nothing deployed is valid: after a rename, `affects`
    lists the old name too.
    """
    if not isinstance(value, list) or not value:
        raise AgentDeployError(ref, "'affects' must be a non-empty list")
    entities = []
    for entry in value:
        kind, *names = entry.split("/") if isinstance(entry, str) else [None]
        if (len(names) not in {"agents": (1,), "modules": (1,), "skills": (1, 2)}.get(kind, ())
                or any(not _is_logical_name(name) for name in names)):
            raise AgentDeployError(
                ref,
                f"invalid entry {entry!r} in 'affects'; expected agents/<agent>, modules/<module>, "
                "skills/<skill> or skills/<skill>/<module>, without file extensions",
            )
        entities.append((kind, names[0]))
        if kind == "skills" and len(names) == 2:
            entities.append(("modules", names[1]))
    return entities


def _is_logical_name(name: str) -> bool:
    return bool(name) and name == name.strip() and name not in (".", "..") and not name.casefold().endswith(".md")
