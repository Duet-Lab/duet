"""Discover, map, and run Duet skill-modules directly from installed bundle sources."""

from __future__ import annotations

import os
import re
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from duet.core.normalization import normalize_path
from duet.core.services.agent_build import collect_dependencies, discover_agents
from duet.core.services.agent_templates import AgentDeployError, frontmatter
from duet.core.services.manifest import read_manifest
from duet.core.services.resolve_paths import Resolution

ENTRY_FILES = ("main.md", "SKILL.md")
SCRIPTS_DIR = "scripts"
REFERENCES_DIR = "references"
UNLISTED_TOP = {SCRIPTS_DIR, "tests", "evals", "spec", "parts"}
UNLISTED_ANYWHERE = {"__pycache__", "node_modules"}
MAX_SNIFF_BYTES = 64 * 1024

_NAME_RE = re.compile(r"^[^\W\d_][\w.-]*$|^\w[\w.-]*$", re.UNICODE)
_OPTION_AT_RE = re.compile(r"^--?[^=\s]+=(?=@)")
_PEP723_RE = re.compile(r"^# /// script\s*$", re.MULTILINE)
_PY_MAIN_RE = re.compile(r"""^if\s+__name__\s*==\s*["']__main__["']\s*:""", re.MULTILINE)
_DENO_LINE_RE = re.compile(r"^// deno run (.*)$")
_DENO_FLAG_RE = re.compile(r"^--(allow|deny)-[a-z-]+(=\S+)?$")
_PY_DOC_RE = re.compile(r'^(?:[rRuU]?)("""|\'\'\')([\s\S]*?)(?:\1|$)')
_GODOT_DESC_RE = re.compile(r'^config/description\s*=\s*"((?:[^"\\]|\\.)*)"', re.MULTILINE)

INSTALL_HINTS = {
    "uv": "Install uv: https://docs.astral.sh/uv/getting-started/installation/",
    "deno": "Install Deno: https://docs.deno.com/runtime/getting_started/installation/",
    "godot": "Install Godot and put `godot` on PATH: https://godotengine.org/download",
}


class ModuleServiceError(Exception):
    """A module lookup, validation, or launch failure with a stable code."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class ModuleLocation:
    name: str
    address: str
    folder: Path
    entry: str


@dataclass(frozen=True)
class ScriptCommand:
    script: str
    runner: str
    usage: str
    summary: str | None


@dataclass(frozen=True)
class RunPlan:
    command: str
    args: list[str]
    env: dict[str, str]


def is_valid_token(value: str) -> bool:
    return (
        bool(value)
        and value == unicodedata.normalize("NFC", value)
        and value not in (".", "..")
        and bool(_NAME_RE.fullmatch(value))
    )


def is_module_name(name: str) -> bool:
    parts = name.split(":")
    return len(parts) == 2 and all(is_valid_token(p) for p in parts)


def installed_bundle_roots(
    project_folders: Mapping[str, str | Path],
    repos_path: Path | None,
) -> dict[str, list[tuple[str, str, Path]]]:
    """Map `bundle.casefold()` -> `[(project_name, bundle_name, bundle_dir)]` for active bundles."""
    specs = discover_agents(project_folders, strict=False)
    declared_modules: list[str] = []
    for folder in project_folders.values():
        manifest = read_manifest(folder)
        if manifest:
            declared_modules.extend(manifest.modules or [])
            declared_modules.extend(manifest.skills or [])

    sources = collect_dependencies(specs.values(), repos_path, project_folders, declared_modules)
    found: dict[str, dict[str, tuple[str, str, Path]]] = {}
    for source in sorted(sources):
        parts = source.split("/", 4)
        if len(parts) < 3 or parts[1] != "instructions":
            continue
        proj = parts[0].lstrip("@")
        if proj not in project_folders:
            continue
        bundle_name = normalize_path(parts[2])
        root_ref = f"@{proj}/instructions/{bundle_name}"
        bundle_dir = Path(project_folders[proj]) / "instructions" / bundle_name
        found.setdefault(bundle_name.casefold(), {})[root_ref] = (proj, bundle_name, bundle_dir)
    return {key: list(entries.values()) for key, entries in found.items()}


def _require_real_entry(path: Path, kind: str, what: str) -> None:
    try:
        st = path.lstat()
    except FileNotFoundError as exc:
        raise ModuleServiceError("missing", f"{what} does not exist: {path}") from exc
    if os.path.islink(path):
        raise ModuleServiceError("symlink", f"{what} is a symbolic link, which Duet does not follow: {path}")
    is_dir = Path(path).is_dir()
    is_file = Path(path).is_file()
    if kind == "directory" and not is_dir:
        raise ModuleServiceError("not_directory", f"{what} is not a directory: {path}")
    if kind == "file" and not is_file:
        raise ModuleServiceError("not_file", f"{what} is not a file: {path}")


def _find_child_nfc(parent: Path, wanted: str) -> Path | None:
    target = normalize_path(wanted)
    try:
        with os.scandir(parent) as it:
            for entry in it:
                if normalize_path(entry.name) == target:
                    return Path(entry.path)
    except OSError:
        return None
    return None


def _available_modules_index(
    roots: Mapping[str, list[tuple[str, str, Path]]],
) -> dict[str, str]:
    """Best-effort map of `<bundle>:<module>` -> `@Project/instructions/<bundle>/modules/<module>` for hints."""
    available: dict[str, str] = {}
    for entries in roots.values():
        if len(entries) != 1:
            continue
        proj, bundle_name, bundle_dir = entries[0]
        modules_dir = bundle_dir / "modules"
        if modules_dir.is_symlink() or not modules_dir.is_dir():
            continue
        try:
            with os.scandir(modules_dir) as it:
                for entry in sorted(it, key=lambda e: e.name):
                    if entry.name.startswith(".") or entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                        continue
                    mod_name = normalize_path(entry.name)
                    mod_path = Path(entry.path)
                    if (mod_path / "main.md").is_file() or (mod_path / "SKILL.md").is_file():
                        full = f"{bundle_name}:{mod_name}"
                        available[full] = f"@{proj}/instructions/{bundle_name}/modules/{mod_name}"
        except OSError:
            continue
    return available


def _hint_for_unknown(requested: str, roots: Mapping[str, list[tuple[str, str, Path]]]) -> str:
    available = _available_modules_index(roots)
    known = sorted(available)
    leaf = requested.split(":")[-1].casefold() if requested else ""
    matches = [m for m in known if m.split(":", 1)[1].casefold() == leaf]
    if len(matches) == 1:
        return f'Use "{matches[0]}" instead.'
    if len(matches) > 1:
        return f"Check the intended bundle. Matching modules: {', '.join(matches)}."
    return "Run `duet module list` to see installed modules." if known else "No Duet modules are installed."


def locate_module(
    requested: str,
    project_folders: Mapping[str, str | Path],
    repos_path: Path | None,
) -> ModuleLocation:
    name = unicodedata.normalize("NFC", requested.strip())
    roots = installed_bundle_roots(project_folders, repos_path)
    if not is_module_name(name):
        hint = _hint_for_unknown(name, roots)
        raise ModuleServiceError(
            "bad_name",
            f"Invalid module name {requested!r}. Expected <bundle>:<module>, not a short name or path. {hint}",
        )

    bundle_req, mod_req = name.split(":", 1)
    entries = roots.get(bundle_req.casefold(), [])
    if not entries and bundle_req.casefold() == "duet-core" and mod_req.casefold() in {"planning", "save", "check"}:
        entries = roots.get("common", [])
    if len(entries) > 1:
        owners = ", ".join(f"@{p}/instructions/{b}" for p, b, _ in entries)
        raise ModuleServiceError(
            "duplicate_bundle",
            f"Duplicate instruction bundle {bundle_req!r}: {owners}. Bundle names must be unique across projects.",
        )
    if not entries:
        hint = _hint_for_unknown(name, roots)
        raise ModuleServiceError("unknown_module", f'No installed module "{name}". {hint}')

    proj, canonical_bundle, _ = entries[0]
    project_root = Path(project_folders[proj])
    if not project_root.is_dir():
        raise ModuleServiceError("missing", f"Project folder @{proj} is not available on this machine: {project_root}")

    # Project root itself may sit behind a cloud-drive symlink; nothing inside it may be a symlink.
    instructions_dir = _find_child_nfc(project_root, "instructions") or (project_root / "instructions")
    _require_real_entry(instructions_dir, "directory", f'The instructions folder of "@{proj}"')
    bundle_dir = _find_child_nfc(instructions_dir, canonical_bundle) or (instructions_dir / canonical_bundle)
    _require_real_entry(bundle_dir, "directory", f'The bundle folder of "{canonical_bundle}"')
    modules_dir = _find_child_nfc(bundle_dir, "modules")
    if modules_dir is None or not modules_dir.exists():
        hint = _hint_for_unknown(name, roots)
        raise ModuleServiceError("unknown_module", f'Bundle "{canonical_bundle}" has no module "{mod_req}". {hint}')
    _require_real_entry(modules_dir, "directory", f'The modules folder of "{canonical_bundle}"')

    mod_dir = _find_child_nfc(modules_dir, mod_req)
    if mod_dir is None and not (modules_dir / mod_req).exists():
        hint = _hint_for_unknown(name, roots)
        raise ModuleServiceError("unknown_module", f'No installed module "{canonical_bundle}:{mod_req}". {hint}')
    mod_dir = mod_dir or (modules_dir / mod_req)
    canonical_mod = normalize_path(mod_dir.name)
    full_name = f"{canonical_bundle}:{canonical_mod}"
    _require_real_entry(mod_dir, "directory", f'The source folder of module "{full_name}"')

    present: list[str] = []
    for candidate in ENTRY_FILES:
        entry_path = mod_dir / candidate
        try:
            entry_path.lstat()
        except FileNotFoundError:
            continue
        _require_real_entry(entry_path, "file", f'The {candidate} of module "{full_name}"')
        present.append(candidate)

    if len(present) != 1:
        if present:
            raise ModuleServiceError(
                "ambiguous_entry",
                f'Module "{full_name}" has both main.md and SKILL.md in {mod_dir}; a module has exactly one entry file.',
            )
        raise ModuleServiceError("missing", f'Module "{full_name}" has neither main.md nor SKILL.md in {mod_dir}.')

    address = f"@{proj}/instructions/{canonical_bundle}/modules/{canonical_mod}"
    return ModuleLocation(name=full_name, address=address, folder=mod_dir, entry=present[0])


def count_lines(raw: bytes) -> int:
    if not raw:
        return 0
    lines = raw.count(b"\n")
    return lines + 1 if raw[-1] != 0x0A else lines


def _file_facts(path: Path) -> dict:
    raw = path.read_bytes()
    return {"path": str(path), "bytes": len(raw), "lines": count_lines(raw)}


def _head_text(path: Path) -> str:
    return path.read_bytes()[:MAX_SNIFF_BYTES].decode("utf-8", errors="replace")


def _python_summary(text: str) -> str | None:
    body = re.sub(r"^#![^\n]*\n", "", text)
    body = re.sub(r"^(#[^\n]*\n|\s*\n)*", "", body)
    match = _PY_DOC_RE.match(body)
    if not match:
        return None
    for line in match.group(2).splitlines():
        if line.strip():
            return line.strip()
    return None


def _deno_summary(text: str) -> str | None:
    for line in text.splitlines()[1:]:
        if not line.startswith("//"):
            break
        cleaned = line[2:].strip()
        if cleaned:
            return cleaned
    return None


def _godot_summary(text: str) -> str | None:
    match = _GODOT_DESC_RE.search(text)
    if not match:
        return None
    unescaped = re.sub(r"\\(.)", r"\1", match.group(1))
    return unescaped.splitlines()[0] if unescaped else None


def deno_permissions(first_line: str, script: str) -> list[str]:
    match = _DENO_LINE_RE.match(first_line.rstrip("\r"))
    if match is None:
        raise ModuleServiceError(
            "no_permissions",
            f'{script} does not declare its permissions: its first line must be "// deno run --allow-... {script} ...".',
        )
    tokens = match.group(1).strip().split()
    if script not in tokens:
        raise ModuleServiceError(
            "no_permissions",
            f"The first line of {script} does not name {script} after its permissions.",
        )
    at = tokens.index(script)
    flags = tokens[:at]
    for flag in flags:
        if not _DENO_FLAG_RE.match(flag):
            raise ModuleServiceError(
                "bad_permissions",
                f'The first line of {script} has "{flag}"; only --allow-* and --deny-* permissions are accepted.',
            )
    return flags


def _deno_usage(text: str, script: str) -> str:
    first = text.splitlines()[0].rstrip("\r") if text else ""
    match = _DENO_LINE_RE.match(first)
    if not match:
        return ""
    tokens = match.group(1).strip().split()
    if script not in tokens:
        return ""
    tail = tokens[tokens.index(script) + 1 :]
    return " ".join(tail)


def list_module_commands(module: ModuleLocation) -> list[ScriptCommand]:
    scripts_dir = module.folder / SCRIPTS_DIR
    try:
        _require_real_entry(scripts_dir, "directory", "The scripts folder")
    except ModuleServiceError as exc:
        if exc.code == "missing":
            return []
        raise

    commands: list[ScriptCommand] = []
    with os.scandir(scripts_dir) as it:
        entries = sorted(it, key=lambda e: e.name)
    for item in entries:
        if not is_valid_token(normalize_path(item.name)) or item.is_symlink():
            continue
        path = Path(item.path)
        if item.is_dir(follow_symlinks=False):
            proj_godot = path / "project.godot"
            if not proj_godot.is_symlink() and proj_godot.is_file():
                commands.append(
                    ScriptCommand(
                        script=item.name,
                        runner="godot",
                        usage="[args...]",
                        summary=_godot_summary(_head_text(proj_godot)),
                    )
                )
            continue
        if not item.is_file(follow_symlinks=False):
            continue
        if item.name.endswith(".py"):
            text = _head_text(path)
            if _PEP723_RE.search(text) or _PY_MAIN_RE.search(text):
                commands.append(
                    ScriptCommand(
                        script=item.name,
                        runner="python",
                        usage="[args...]",
                        summary=_python_summary(text),
                    )
                )
        elif item.name.endswith(".ts"):
            text = _head_text(path)
            first = text.splitlines()[0].rstrip("\r") if text else ""
            if _DENO_LINE_RE.match(first):
                usage = _deno_usage(text, item.name) or "[args...]"
                commands.append(
                    ScriptCommand(
                        script=item.name,
                        runner="deno",
                        usage=usage,
                        summary=_deno_summary(text),
                    )
                )
    return commands


def load_module(
    requested: str,
    project_folders: Mapping[str, str | Path],
    repos_path: Path | None,
) -> tuple[dict, str]:
    module = locate_module(requested, project_folders, repos_path)
    references: list[dict] = []
    materials: list[dict] = []

    def walk(directory: Path, top: str | None) -> None:
        with os.scandir(directory) as it:
            items = sorted(it, key=lambda e: e.name)
        for item in items:
            if item.name.startswith(".") or item.name in UNLISTED_ANYWHERE:
                continue
            if top is None and (item.name in UNLISTED_TOP or item.name in ENTRY_FILES):
                continue
            path = Path(item.path)
            if item.is_symlink():
                raise ModuleServiceError(
                    "symlink",
                    f'Module "{module.name}" contains a symbolic link, which Duet does not follow: {path}',
                )
            if item.is_dir(follow_symlinks=False):
                walk(path, top or item.name)
                continue
            if not item.is_file(follow_symlinks=False):
                raise ModuleServiceError(
                    "not_file",
                    f'Module "{module.name}" contains something that is neither a file nor a folder: {path}',
                )
            if top == REFERENCES_DIR:
                references.append(_file_facts(path))
            else:
                materials.append({"path": str(path), "bytes": item.stat(follow_symlinks=False).st_size})

    entry_facts = _file_facts(module.folder / module.entry)
    walk(module.folder, None)
    commands = list_module_commands(module)
    body = {
        "name": module.name,
        "address": module.address,
        "folder": str(module.folder),
        "entry": entry_facts,
        "references": references,
        "files": materials,
        "commands": [
            {"script": c.script, "runner": c.runner, "usage": c.usage, "summary": c.summary}
            for c in commands
        ],
    }
    return body, format_loaded_module(body)


def _plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def format_loaded_module(loaded: dict) -> str:
    entry = loaded["entry"]
    lines = [
        f"Module: {loaded['name']}",
        f"Folder: {loaded['folder']}",
        f"Entry: {entry['path']} ({_plural(entry['bytes'], 'byte')}, {_plural(entry['lines'], 'line')})",
        f"Read the whole entry file in order, from its first line to line {entry['lines']}, before acting on it; "
        "if your reader truncates, continue in chunks. Relative paths in it start in the Folder printed above.",
    ]
    if loaded["references"]:
        lines.extend(["", "References (read when the entry file says so):"])
        for ref in loaded["references"]:
            lines.append(
                f"- {ref['path']} ({_plural(ref['bytes'], 'byte')}, {_plural(ref['lines'], 'line')})"
            )
    if loaded["files"]:
        lines.extend(["", "Files (assets, templates and other materials the entry file names):"])
        for item in loaded["files"]:
            lines.append(f"- {item['path']} ({_plural(item['bytes'], 'byte')})")
    if loaded["commands"]:
        lines.extend(["", "Commands (run with `duet module run`):"])
        for cmd in loaded["commands"]:
            call = f"duet module run {loaded['name']} {cmd['script']} -- {cmd['usage']}"
            kind = " (opens a Godot window; returns when it closes)" if cmd["runner"] == "godot" else ""
            summary = f" — {cmd['summary']}" if cmd.get("summary") else ""
            lines.append(f"- `{call}`{kind}{summary}")
    return "\n".join(lines)


def list_modules(
    project_folders: Mapping[str, str | Path],
    repos_path: Path | None,
    *,
    bundle: str | None = None,
) -> tuple[dict, str]:
    roots = installed_bundle_roots(project_folders, repos_path)
    wanted = normalize_path(bundle).casefold() if bundle else None
    rows: list[dict] = []

    for key in sorted(roots):
        if wanted and key != wanted:
            continue
        entries = roots[key]
        if len(entries) > 1:
            owners = ", ".join(f"@{p}/instructions/{b}" for p, b, _ in entries)
            raise ModuleServiceError(
                "duplicate_bundle",
                f"Duplicate instruction bundle {entries[0][1]!r}: {owners}. Bundle names must be unique across projects.",
            )
        proj, bundle_name, bundle_dir = entries[0]
        modules_dir = bundle_dir / "modules"
        if modules_dir.is_symlink() or not modules_dir.is_dir():
            continue
        try:
            with os.scandir(modules_dir) as it:
                mod_entries = sorted(it, key=lambda e: e.name)
        except OSError:
            continue
        for entry in mod_entries:
            if entry.name.startswith(".") or entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                continue
            mod_name = normalize_path(entry.name)
            mod_path = Path(entry.path)
            entry_file = (
                mod_path / "main.md"
                if (mod_path / "main.md").is_file() and not (mod_path / "main.md").is_symlink()
                else (
                    mod_path / "SKILL.md"
                    if (mod_path / "SKILL.md").is_file() and not (mod_path / "SKILL.md").is_symlink()
                    else None
                )
            )
            if entry_file is None:
                continue
            full_name = f"{bundle_name}:{mod_name}"
            address = f"@{proj}/instructions/{bundle_name}/modules/{mod_name}"
            read_when = None
            description = None
            commands: list[str] = []
            try:
                meta, _ = frontmatter(entry_file.read_text(encoding="utf-8"), f"{address}/{entry_file.name}")
                if isinstance(meta, dict):
                    if isinstance(meta.get("read_when"), str) and meta["read_when"].strip():
                        read_when = meta["read_when"].strip()
                    if isinstance(meta.get("description"), str) and meta["description"].strip():
                        description = meta["description"].strip()
                    if isinstance(meta.get("commands"), list):
                        for item in meta["commands"]:
                            if isinstance(item, dict) and isinstance(item.get("call"), str):
                                commands.append(item["call"].strip())
            except (OSError, UnicodeError, AgentDeployError):
                pass
            rows.append({
                "name": full_name,
                "bundle": bundle_name,
                "address": address,
                "read_when": read_when,
                "description": description,
                "commands": commands,
            })

    if wanted and wanted not in roots:
        raise ModuleServiceError("unknown_bundle", f"No installed instruction bundle {bundle!r}.")

    rows.sort(key=lambda r: r["name"].casefold())
    if not rows:
        return {"modules": []}, "No modules found."
    text_lines = []
    for row in rows:
        summary = row["read_when"] or row["description"] or ""
        cmds = f" [{'; '.join(row['commands'])}]" if row["commands"] else ""
        tail = f" — {summary}" if summary else ""
        text_lines.append(f"{row['name']}  ({row['address']}){cmds}{tail}")
    return {"modules": rows}, "\n".join(text_lines)


def expand_module_arguments(
    argv: list[str],
    resolve_fn: Callable[[list[str]], list[Resolution]],
) -> list[str]:
    result = list(argv)
    pending: list[tuple[int, str, str]] = []
    for idx, arg in enumerate(argv):
        match = _OPTION_AT_RE.match(arg)
        prefix = match.group(0) if match else ""
        value = arg[len(prefix) :]
        if not value.startswith("@") or value == "@":
            continue
        if value.startswith("@@"):
            result[idx] = prefix + value[1:]
        else:
            pending.append((idx, prefix, value))
    if not pending:
        return result
    resolutions = resolve_fn([addr for _, _, addr in pending])
    for (idx, prefix, address), res in zip(pending, resolutions):
        if res.error:
            raise ModuleServiceError(
                res.error_code or "resolve_failed",
                f"{address}: {res.error} Use @@ for a literal @.",
            )
        if res.absolute is None or not res.absolute.is_absolute():
            raise ModuleServiceError(
                "invalid_resolution",
                f"Duet did not return an absolute path for {address}.",
            )
        result[idx] = prefix + str(res.absolute)
    return result


def plan_module_run(module: ModuleLocation, requested_script: str, args: list[str]) -> RunPlan:
    script = unicodedata.normalize("NFC", requested_script.strip())
    if not is_valid_token(script) or "/" in script or "\\" in script:
        raise ModuleServiceError(
            "bad_script",
            f"Invalid script name {requested_script!r}. See `duet module load {module.name}` for the script names.",
        )
    scripts_dir = module.folder / SCRIPTS_DIR
    try:
        _require_real_entry(scripts_dir, "directory", f'The scripts folder of module "{module.name}"')
    except ModuleServiceError as exc:
        if exc.code == "missing":
            raise ModuleServiceError(
                "unknown_script",
                f'Module "{module.name}" has no scripts. Check the module name.',
            ) from exc
        raise

    path = _find_child_nfc(scripts_dir, script) or (scripts_dir / script)
    try:
        path.lstat()
    except FileNotFoundError as exc:
        known = [c.script for c in list_module_commands(module)]
        suffix = f" Commands: {', '.join(known)}." if known else " This module has no runnable commands."
        raise ModuleServiceError(
            "unknown_script",
            f'Module "{module.name}" has no script "{script}".{suffix}',
        ) from exc

    if path.is_symlink():
        raise ModuleServiceError(
            "symlink",
            f'Script "{script}" is a symbolic link, which Duet does not follow.',
        )
    if path.is_dir():
        _require_real_entry(path / "project.godot", "file", f'The project.godot of "{script}"')
        return RunPlan(command="godot", args=["--path", str(path), "--", *args], env={})
    if not path.is_file():
        raise ModuleServiceError("bad_script", f'"{script}" is not a file.')
    if path.name.endswith(".py"):
        existing_py = os.environ.get("PYTHONPATH", "")
        py_path = f"{module.folder}{os.pathsep}{existing_py}" if existing_py else str(module.folder)
        return RunPlan(
            command="uv",
            args=["run", "--no-project", "--script", str(path), *args],
            env={"PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": py_path},
        )
    if path.name.endswith(".ts"):
        first = _head_text(path).splitlines()[0] if path.stat().st_size else ""
        permissions = deno_permissions(first, path.name)
        return RunPlan(
            command="deno",
            args=["run", "--no-prompt", "--no-config", *permissions, str(path), *args],
            env={},
        )
    raise ModuleServiceError(
        "bad_script",
        f'Duet runs only .py and .ts scripts and Godot project folders; "{script}" is neither.',
    )
