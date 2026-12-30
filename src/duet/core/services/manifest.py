"""Strict reader of a project's declarations: `context.json` (v4) and `INDEX.md`.

A project is a folder with `context.json`. Its declarations live in two files:

- `context.json`, schema v4: `meta`, `git_repos`, `reference_repos`,
  `description`, `mcp_servers`, and two instruction declarations:
  `skills` (alpha paths to the client's standalone skills, skill-modules
  included) and `modules` (full alpha paths to bundle skill-modules,
  `@<Project>/instructions/<bundle>/modules/<name>`, that the project gives
  the agents of its tickets' workspaces). The project folder itself always
  runs `GeneralPurpose`, so it declares no agent. `agents` lists, in display
  order, the agents the new-thread form offers in the project's tickets:
  `{"Genesis": "subtree", "Архивариус": "project"}`, where `subtree` reaches
  nested projects and `project` stays in the project's own tickets. Retired keys
  (`workspace_type`, `system_prompt`, `default_agent`, `agent`) are rejected;
  unrelated third-party keys are ignored.
- the YAML frontmatter of the project's `INDEX.md`: `name` (required),
  `icon`, and `ticket-code` — a three-letter code of the project's own
  tickets (`DUE`), `inherit` (a desk working on the tickets of its nearest
  ancestor that has a code of its own), or absent (no tickets).

`name`, `icon` and `ticket_code` are not read from `context.json`.
Backend never writes `context.json`. In `INDEX.md` it writes one thing: the
`ticket-code` line of a project that has none, when the person assigns a code
(`services/navigator.py`). `read_index_header` and `with_ticket_code` serve that.
"""

from __future__ import annotations

import io
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

import yaml

from duet.core.description import frontmatter_block, read_frontmatter

from .at_paths import AtPathError, parse_at_path


MANIFEST_FILENAME = "context.json"
INDEX_FILENAME = "INDEX.md"
TARGET_VERSION = 4

# A project's own ticket code: exactly three uppercase Latin letters (`DUE`).
TICKET_CODE_RE = re.compile(r"[A-Z]{3}")
# `ticket-code: inherit`: the project's tickets are those of its nearest
# ancestor with a code of its own.
INHERIT = "inherit"
TICKET_CODE_FIELD = "ticket-code"
# Codes that can't be assigned: a code names a folder in DuetData, and Windows
# can't create folders with these names.
RESERVED_TICKET_CODES = frozenset({"CON", "PRN", "AUX", "NUL"})
# A project folder always runs `GeneralPurpose`; agents are chosen per BB thread.
_NO_PROJECT_AGENT = (
    "{key} is retired; a project folder always runs GeneralPurpose, and a BB thread "
    "chooses its own agent. Give the agents of the project's tickets bundle modules "
    'with "modules": ["@<Project>/instructions/<bundle>/modules/<name>"]'
)


@dataclass
class Manifest:
    version: int
    name: str
    icon: str | None = None
    meta: bool = False
    git_repos: dict[str, str] | None = None
    reference_repos: dict[str, str] | None = None
    description: str | None = None
    skills: list[str] | None = None
    # Full alpha paths of bundle modules, canonical form; resolved where they are installed.
    modules: list[str] | None = None
    # `mcp_servers` as written: the deploy checks the entries, so that one bad
    # server doesn't take the project out of the registry.
    mcp_servers: dict | None = None
    # `ticket-code` as written: a code (`DUE`), `inherit`, or None.
    ticket_code: str | None = None
    # Agents offered in the new-thread form, in display order: name -> AGENT_SCOPES.
    agents: dict[str, str] | None = None

    @property
    def own_ticket_code(self) -> str | None:
        """The project's own ticket code; None for `inherit` or no code."""
        return self.ticket_code if self.ticket_code and self.ticket_code != INHERIT else None

    @property
    def inherits_tickets(self) -> bool:
        return self.ticket_code == INHERIT


def read_manifest(
    folder: Path | str | None,
    errors: list[dict] | None = None,
    *,
    listed_names: Iterable[str] | None = None,
) -> Manifest | None:
    """Read a workspace's declarations: `context.json` and the frontmatter of `INDEX.md`.

    Returns:
        Manifest when `context.json` is a valid v4 manifest and `INDEX.md`
        names the workspace.
        None when `context.json` is absent (not an error: the folder is not a
        workspace), invalid, of another version, or when `INDEX.md` gives no
        `name`.

    The scanner passes the folder listing. During a scan, propagate I/O
    errors, including a listed file that disappeared before we opened it.
    A genuinely absent declaration keeps its usual meaning.

    Errors (when `errors` list provided):
        - `invalid_manifest`: `context.json` present but not parseable as JSON
          or of the wrong shape.
        - `unrecognized_manifest_version`: `version` is not 4.
        - `missing_workspace_name`: the folder has `context.json`, but its
          `INDEX.md` is missing, has no frontmatter, or its frontmatter has
          no `name`.
        - `invalid_workspace_index`: the frontmatter of `INDEX.md` can't be
          read, or `name` / `icon` has the wrong type. A bad `icon` is
          dropped and the workspace stays registered.
        - `invalid_agents`: `agents` is not an object of agent names to
          `subtree` or `project`. Only the field is dropped: a typo in the
          form's list must not unregister the workspace.
        - `invalid_ticket_code`: `ticket-code` is neither three uppercase
          Latin letters nor `inherit`. Only the field is dropped, because a
          typo in the code must not unregister the whole workspace.

    Backend never writes manifests; upgrades happen in Host.
    """
    if not folder:
        return None

    manifest_path = Path(folder) / MANIFEST_FILENAME
    try:
        text = manifest_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        if listed_names is not None and MANIFEST_FILENAME in listed_names:
            raise
        return None
    except (OSError, UnicodeError) as e:
        if listed_names is not None and isinstance(e, OSError):
            raise
        if errors is not None:
            errors.append({
                "path": str(manifest_path),
                "reason_code": "invalid_manifest",
                "description": f"Cannot read context.json at {folder}: {e}",
            })
        return None

    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        if errors is not None:
            errors.append({
                "path": str(manifest_path),
                "reason_code": "invalid_manifest",
                "description": f"Invalid JSON in context.json at {folder}: {e}",
            })
        return None

    if not isinstance(data, dict):
        _record_invalid(errors, manifest_path, folder, "must be a JSON object")
        return None

    version = data.get("version")
    if version != TARGET_VERSION:
        if errors is not None:
            errors.append({
                "path": str(manifest_path),
                "reason_code": "unrecognized_manifest_version",
                "description": (
                    f"context.json at {folder} has version={version!r}; "
                    f"backend only reads version={TARGET_VERSION}"
                ),
            })
        return None

    meta_raw = data.get("meta", False)
    if not isinstance(meta_raw, bool):
        _record_invalid(
            errors, manifest_path, folder,
            f"`meta` must be a boolean when present, got {type(meta_raw).__name__}",
        )
        return None

    description = data.get("description")
    if description is not None and not isinstance(description, str):
        _record_invalid(
            errors, manifest_path, folder,
            f"`description` must be a string when present, got {type(description).__name__}",
        )
        return None

    ref_repos_raw = data.get("reference_repos")
    ref_repos: dict[str, str] | None
    if ref_repos_raw is None:
        ref_repos = None
    elif isinstance(ref_repos_raw, dict):
        for k, v in ref_repos_raw.items():
            if not isinstance(k, str) or not k.strip():
                _record_invalid(
                    errors, manifest_path, folder,
                    f"`reference_repos` keys must be non-empty strings, got {k!r}",
                )
                return None
            if not isinstance(v, str) or not v.strip():
                _record_invalid(
                    errors, manifest_path, folder,
                    f"`reference_repos[{k!r}]` must be a non-empty string, got {v!r}",
                )
                return None
        ref_repos = dict(ref_repos_raw) if ref_repos_raw else None
    else:
        _record_invalid(
            errors, manifest_path, folder,
            f"`reference_repos` must be an object when present, got {type(ref_repos_raw).__name__}",
        )
        return None

    git_repos_raw = data.get("git_repos")
    git_repos: dict[str, str] | None
    if git_repos_raw is None:
        git_repos = None
    elif not isinstance(git_repos_raw, dict):
        _record_invalid(
            errors, manifest_path, folder,
            "git_repos must be an object when present",
        )
        return None
    elif not git_repos_raw:
        _record_invalid(
            errors, manifest_path, folder,
            "git_repos must be non-empty when present",
        )
        return None
    else:
        for alias, url in git_repos_raw.items():
            if not isinstance(alias, str) or not alias.strip():
                _record_invalid(
                    errors, manifest_path, folder,
                    "git_repos keys must be non-empty strings",
                )
                return None
            if not isinstance(url, str) or not url.strip():
                _record_invalid(
                    errors, manifest_path, folder,
                    f"git_repos[{alias!r}] must be a non-empty string",
                )
                return None
        # Shared-namespace check: alias must not overlap with reference_repos.
        if ref_repos:
            overlap = set(git_repos_raw).intersection(ref_repos)
            if overlap:
                alias = next(iter(overlap))
                _record_invalid(
                    errors, manifest_path, folder,
                    f"alias '{alias}' is in both git_repos and reference_repos",
                )
                return None
        # Preserve insertion order (Python 3.7+ dict invariant): repos are
        # listed to agents in the order keys appeared in the manifest.
        git_repos = dict(git_repos_raw)

    for retired_key, hint in (
        ("workspace_type", "workspace_type is retired; agents live in <Project>/instructions/<bundle>/agents/"),
        ("system_prompt", _NO_PROJECT_AGENT.format(key="system_prompt")),
        ("default_agent", _NO_PROJECT_AGENT.format(key="default_agent")),
        ("agent", _NO_PROJECT_AGENT.format(key="agent")),
    ):
        if retired_key in data:
            _record_invalid(errors, manifest_path, folder, hint)
            return None

    skills, ok = _read_at_path_list(data, "skills", errors, manifest_path, folder)
    if not ok:
        return None

    modules, ok = _read_module_paths(data, errors, manifest_path, folder)
    if not ok:
        return None

    mcp_servers = data.get("mcp_servers")
    if mcp_servers is not None and not isinstance(mcp_servers, dict):
        _record_invalid(
            errors, manifest_path, folder,
            f"`mcp_servers` must be an object when present, got {type(mcp_servers).__name__}",
        )
        return None

    agents = _read_agents(data.get("agents"), errors, manifest_path, folder)

    fields = _read_index_fields(Path(folder), errors, listed_names)
    if fields is None:
        return None
    name, icon, ticket_code = fields

    return Manifest(
        version=version,
        name=name,
        icon=icon,
        meta=meta_raw,
        git_repos=git_repos,
        reference_repos=ref_repos,
        description=description,
        skills=skills,
        modules=modules,
        mcp_servers=mcp_servers,
        ticket_code=ticket_code,
        agents=agents,
    )


AGENT_SCOPES = ("subtree", "project")


def _read_agents(
    raw: object,
    errors: list[dict] | None,
    manifest_path: Path,
    folder: Path | str,
) -> dict[str, str] | None:
    """Parse optional `agents`; keep the key order, which is the display order.

    Whether each agent exists is not checked here: an unknown name just shows nothing.
    """
    if raw is None:
        return None
    problem = None
    if not isinstance(raw, dict):
        problem = f"`agents` must be an object when present, got {type(raw).__name__}"
    else:
        for name, scope in raw.items():
            if not name.strip():
                problem = "`agents` keys must be non-empty agent names"
            elif scope not in AGENT_SCOPES:
                problem = f"`agents[{name!r}]` must be one of {', '.join(AGENT_SCOPES)}, got {scope!r}"
            if problem:
                break
    if problem:
        if errors is not None:
            errors.append({
                "path": str(manifest_path),
                "reason_code": "invalid_agents",
                "description": f"context.json at {folder}: {problem}; field ignored",
            })
        return None
    return dict(raw) or None


def _record_invalid(
    errors: list[dict] | None,
    manifest_path: Path,
    folder: Path | str,
    detail: str,
) -> None:
    if errors is None:
        return
    errors.append({
        "path": str(manifest_path),
        "reason_code": "invalid_manifest",
        "description": f"context.json at {folder}: {detail}",
    })


def _read_at_path_list(
    data: dict,
    key: str,
    errors: list[dict] | None,
    manifest_path: Path,
    folder: Path | str,
) -> tuple[list[str] | None, bool]:
    """Parse an optional list-of-@-paths field (`skills`).

    @-path *resolution* happens later (deploy); here we only
    validate shape — a list of non-empty strings. Returns (value_or_None, ok).
    """
    raw = data.get(key)
    if raw is None:
        return None, True
    if not isinstance(raw, list):
        _record_invalid(
            errors, manifest_path, folder,
            f"`{key}` must be a list when present, got {type(raw).__name__}",
        )
        return None, False
    for item in raw:
        if not isinstance(item, str) or not item.strip():
            _record_invalid(
                errors, manifest_path, folder,
                f"`{key}` entries must be non-empty strings",
            )
            return None, False
    return list(raw), True


def _read_module_paths(
    data: dict,
    errors: list[dict] | None,
    manifest_path: Path,
    folder: Path | str,
) -> tuple[list[str] | None, bool]:
    """Parse optional `modules`: full alpha paths `@<Project>/instructions/<bundle>/modules/<name>`.

    Only the form is checked here; whether the module exists is the business
    of the deploy that installs it. Returns (canonical paths or None, ok).
    """
    raw, ok = _read_at_path_list(data, "modules", errors, manifest_path, folder)
    if raw is None:
        return None, ok
    modules: list[str] = []
    for entry in raw:
        try:
            address = parse_at_path(entry)
        except AtPathError:
            address = None
        parts = address.rest.split("/") if address else []
        if len(parts) != 4 or parts[0] != "instructions" or parts[2] != "modules":
            _record_invalid(
                errors, manifest_path, folder,
                f"`modules` entries must be full alpha paths "
                f"@<Project>/instructions/<bundle>/modules/<name>, got {entry!r}",
            )
            return None, False
        modules.append(f"@{address.head}/{address.rest}")
    return modules, True


def _read_index_fields(
    folder: Path,
    errors: list[dict] | None,
    listed_names: Iterable[str] | None,
) -> tuple[str, str | None, str | None] | None:
    """(name, icon, ticket-code) from the frontmatter of the workspace's `INDEX.md`.

    None when there is no usable `name`: a strict reader must not fall back
    to the folder name and register a workspace nobody named.
    """
    index_path = folder / INDEX_FILENAME

    def report(reason_code: str, detail: str) -> None:
        if errors is not None:
            errors.append({
                "path": str(index_path),
                "reason_code": reason_code,
                "description": f"INDEX.md of the project at {folder}: {detail}",
            })

    try:
        fields = read_frontmatter(index_path)
    except FileNotFoundError:
        report("missing_workspace_name",
               "the file is missing; a folder with context.json needs an INDEX.md "
               "whose frontmatter gives the project's `name`")
        if listed_names is not None and INDEX_FILENAME in listed_names:
            raise
        return None
    except (OSError, UnicodeError, ValueError) as e:
        if listed_names is not None and isinstance(e, OSError):
            raise
        report("invalid_workspace_index", f"the frontmatter can't be read: {e}")
        return None
    if fields is None:
        report("missing_workspace_name",
               "no frontmatter; it must give the project's `name`")
        return None

    name = fields.get("name")
    if name is None:
        report("missing_workspace_name", "the frontmatter has no `name`")
        return None
    if not isinstance(name, str) or not name.strip():
        report("invalid_workspace_index",
               f"`name` must be a non-empty string, got {name!r}")
        return None

    icon = fields.get("icon")
    if icon is not None and not isinstance(icon, str):
        report("invalid_workspace_index",
               f"`icon` must be a string when present, got {icon!r}; field ignored")
        icon = None

    ticket_code = fields.get("ticket-code")
    if ticket_code is not None and not (
        isinstance(ticket_code, str)
        and (TICKET_CODE_RE.fullmatch(ticket_code) or ticket_code == INHERIT)
    ):
        report("invalid_ticket_code",
               f"`ticket-code` must be three uppercase Latin letters or `{INHERIT}`, "
               f"got {ticket_code!r}; field ignored")
        ticket_code = None

    return name, icon or None, ticket_code


@dataclass(frozen=True)
class IndexHeader:
    """An `INDEX.md` read for editing: its exact text and what its frontmatter says."""

    text: str
    fields: dict
    # Top-level keys written more than once. YAML keeps only the last value.
    repeated: frozenset[str]


def read_index_header(folder: Path) -> IndexHeader | None:
    """Read the `INDEX.md` of a workspace without changing a byte of it.

    Unlike `read_manifest`, it tells a header without a field from a header
    that can't be trusted.

    Returns:
        The header, or None when there is no `INDEX.md` or it has no frontmatter.

    Raises:
        OSError: the file can't be read.
        ValueError: not UTF-8, an unclosed frontmatter, invalid YAML, or not a mapping.
    """
    try:
        # Bytes, because `read_text` would translate CRLF to LF.
        text = (folder / INDEX_FILENAME).read_bytes().decode("utf-8")
    except FileNotFoundError:
        return None
    return _parse_index_header(text)


def _parse_index_header(text: str) -> IndexHeader | None:
    # With the line endings `read_frontmatter` gets from `read_text`, so that both
    # see the same header: a file may separate its lines with a bare CR.
    translated = io.StringIO(text, newline=None).read()
    block = frontmatter_block(translated)
    if block is None:
        if re.match(r"\ufeff?---[ \t]*(?:\n|\Z)", translated):
            raise ValueError("the frontmatter is not closed")
        return None
    try:
        node = yaml.compose(block, Loader=yaml.SafeLoader)
        fields = yaml.safe_load(block)
    except yaml.YAMLError as error:
        raise ValueError(f"invalid YAML: {error}") from error
    if node is None:
        return IndexHeader(text, {}, frozenset())
    if not isinstance(fields, dict):
        raise ValueError("the frontmatter is not a mapping of fields")
    keys = [key.value for key, _ in node.value if isinstance(key, yaml.ScalarNode)]
    return IndexHeader(text, fields, frozenset(k for k in keys if keys.count(k) > 1))


def with_ticket_code(header: IndexHeader, value: str) -> str:
    """The text of an `INDEX.md` with one line added: `ticket-code: "<value>"`.

    The line goes last in the frontmatter, in the file's own line ending; every
    other byte stays. The value is quoted, or YAML would read `YES` and `OFF`
    as booleans.

    Raises:
        ValueError: the frontmatter is written in a form where one more line
            doesn't add a field, such as `{name: Lab}`, or its lines end in a bare CR.
    """
    block = frontmatter_block(header.text)
    if block is None:
        raise ValueError("a field can't be added to frontmatter with such line endings")
    start = header.text.index("\n") + 1
    end = start + len(block)
    newline = "\r\n" if header.text[:start].endswith("\r\n") else "\n"
    text = f'{header.text[:end]}{TICKET_CODE_FIELD}: "{value}"{newline}{header.text[end:]}'
    written = _parse_index_header(text)
    if written is None or written.fields != {**header.fields, TICKET_CODE_FIELD: value}:
        raise ValueError("a field can't be added to frontmatter written this way")
    return text


def read_reference_repos(folder: Path | str | None) -> dict[str, str] | None:
    """Return `{name: url}` from the workspace's manifest, or None if absent."""
    manifest = read_manifest(folder)
    if not manifest or not manifest.reference_repos:
        return None
    return dict(manifest.reference_repos)


def read_git_repos(folder: Path | str | None) -> dict[str, str] | None:
    """Return `{alias: url}` from the workspace's manifest, or None if absent."""
    manifest = read_manifest(folder)
    if not manifest or not manifest.git_repos:
        return None
    return dict(manifest.git_repos)
