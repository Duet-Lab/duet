"""Discover instruction bundles and compile agents with their skill-modules.

A project folder gets copies of its agent's modules, rendered in staging
(`build_agent_bundle`). A BB agent environment reads its modules in place, in
their bundles on the machine of execution (`build_agent_environment`): the
build checks them and names their sources, and copies nothing.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from chevron.tokenizer import ChevronError, tokenize
from duet.core.normalization import normalize_path
from .agent_templates import AgentDeployError, Templates, canonical, frontmatter, include_ref
from .at_paths import canonical_at_path, resolve_at_path
from .skill_files import DEV_CACHE_DIRS, SKILL_EXCLUDED_DIRS

PROVIDERS = ("claude", "codex", "antigravity")
_AGENT_NAME_RE = re.compile(r"\w[\w.-]*")
_PARTIAL_FALLBACK_RE = re.compile(r"\{\{>\s*([^}\s]+)\s*\}\}")
_RESERVED_MODULE_NAMES = {".pruned": "Duet's reserved backup directory"}


@dataclass
class AgentSpec:
    name: str
    icon: str
    description: str
    keep_coding_instructions: bool
    retired: bool
    visible: bool
    owner_project: str
    owner_folder: Path
    bundle: str
    bundle_folder: Path
    bundle_ref: str
    prompt_path: Path
    prompt_ref: str
    modules: list[str]
    commands: list[dict[str, str]]
    mcp_servers: dict | None
    raw_frontmatter: dict = field(default_factory=dict)


@dataclass
class AgentBuild:
    spec: AgentSpec
    prompt_ref: str
    prompts: dict[str, str]
    # `(name, directory, banner_ref)`: the staged copy in a project folder
    # build, the source itself in a BB build.
    modules: list[tuple[str, Path, str]]
    dependencies: set[str] = field(default_factory=set)
    # BB only: `bundle:module` -> its alpha path, the environment's `.duet/modules.json`.
    module_sources: dict[str, str] = field(default_factory=dict)


def _opt_string(data: dict, key: str, ref: str) -> str | None:
    if key not in data or data[key] is None:
        return None
    value = data[key]
    if not isinstance(value, str) or not value.strip():
        raise AgentDeployError(ref, f"invalid frontmatter field {key!r}; expected a non-empty string")
    return value.strip()


def _bool_field(data: dict, key: str, ref: str, default: bool = False) -> bool:
    if key not in data or data[key] is None:
        return default
    value = data[key]
    if not isinstance(value, bool):
        raise AgentDeployError(ref, f"frontmatter field {key!r} must be a boolean")
    return value


def _paths(data: dict, key: str, ref: str) -> list[str]:
    value = data.get(key)
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(s, str) and s.strip() for s in value):
        raise AgentDeployError(ref, f"{key!r} must be a list of alpha paths")
    return [canonical(s) for s in value]


def _commands(data: dict, ref: str, *, allow_procedure: bool = False) -> list[dict[str, str]]:
    raw = data.get("commands")
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise AgentDeployError(ref, "'commands' must be a list of {call, summary} objects")
    parsed: list[dict[str, str]] = []
    allowed = {"call", "summary", *({"procedure"} if allow_procedure else set())}
    for item in raw:
        if not isinstance(item, dict) or set(item) - allowed:
            raise AgentDeployError(
                ref,
                f"invalid entry in 'commands'; expected keys {sorted(allowed)}",
            )
        call = item.get("call")
        summary = item.get("summary")
        if not isinstance(call, str) or not call.strip() or not isinstance(summary, str) or not summary.strip():
            raise AgentDeployError(ref, "each command requires non-empty string 'call' and 'summary'")
        entry = {"call": call.strip(), "summary": summary.strip()}
        if allow_procedure and "procedure" in item and item["procedure"] is not None:
            proc = item["procedure"]
            if not isinstance(proc, str) or not proc.strip():
                raise AgentDeployError(ref, "command 'procedure' must be a non-empty string when present")
            entry["procedure"] = proc.strip()
        parsed.append(entry)
    return parsed


def _unique(name: str, ref: str, used: dict[str, str]) -> str:
    key = unicodedata.normalize("NFC", name).casefold()
    if key in used:
        raise AgentDeployError(ref, f"destination name {name!r} conflicts with {used[key]}")
    used[key] = ref
    return key


def _copy_tree(src: Path, dst: Path | None, ref: str, excluded_dirs: frozenset[str], *,
               keep_empty: bool = False, skip_root_files: frozenset[str] = frozenset(),
               skip_root_dirs: frozenset[str] = frozenset()) -> None:
    """Copy regular files and directories, rejecting symlinks and skipping excluded dirs.

    Without `dst`, only check the tree: what a module read in place exposes
    obeys the same rules as what a copy would hold.
    """
    if src.is_symlink() or not src.is_dir():
        raise AgentDeployError(ref, "expected a directory, not a file or symlink")
    if keep_empty and dst is not None:
        dst.mkdir(parents=True, exist_ok=True)
    names: dict[str, str] = {}
    try:
        for child in sorted(src.iterdir()):
            if child.name in skip_root_files and child.is_file():
                continue
            if (child.name in excluded_dirs or child.name in skip_root_dirs) and child.is_dir():
                continue
            child_ref = f"{ref}/{child.name}"
            _unique(child.name, child_ref, names)
            if child.is_symlink():
                raise AgentDeployError(child_ref, "symlinks in a skill or module source are not supported")
            target = dst / child.name if dst is not None else None
            if child.is_dir():
                child_excluded = DEV_CACHE_DIRS if (skip_root_dirs and child.name in ("references", "assets")) else excluded_dirs
                _copy_tree(child, target, child_ref, child_excluded, keep_empty=keep_empty)
            elif child.is_file():
                if target is not None:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(child, target)
            else:
                raise AgentDeployError(child_ref, "expected a regular file")
    except OSError as exc:
        raise AgentDeployError(ref, f"cannot stage source tree: {exc}") from exc


def parse_agent_file(
    prompt_path: Path,
    owner_project: str,
    owner_folder: Path,
    bundle: str,
    bundle_folder: Path,
) -> AgentSpec:
    bundle_ref = f"@{owner_project}/instructions/{bundle}"
    prompt_ref = f"{bundle_ref}/agents/{prompt_path.name}"
    if prompt_path.is_symlink() or not prompt_path.is_file():
        raise AgentDeployError(prompt_ref, "expected a regular Markdown file, not a symlink")
    try:
        text = prompt_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise AgentDeployError(prompt_ref, f"cannot read UTF-8 source: {exc}") from exc
    meta, body = frontmatter(text, prompt_ref)
    if not body.strip():
        raise AgentDeployError(prompt_ref, "empty prompt body")
    if "skills" in meta:
        raise AgentDeployError(
            prompt_ref,
            "'skills' is not allowed in agent frontmatter; declare 'modules' on the agent or 'skills' in project context.json",
        )
    stem = normalize_path(prompt_path.stem)
    declared_name = _opt_string(meta, "name", prompt_ref)
    if declared_name is None:
        raise AgentDeployError(prompt_ref, f"missing required frontmatter field 'name' (expected {stem!r})")
    if normalize_path(declared_name) != stem:
        raise AgentDeployError(prompt_ref, f"frontmatter 'name' {declared_name!r} must match filename stem {stem!r}")
    if not _AGENT_NAME_RE.fullmatch(declared_name):
        raise AgentDeployError(prompt_ref, f"unusable agent name {declared_name!r}")

    icon = ""
    if "icon" in meta and meta["icon"] is not None:
        if not isinstance(meta["icon"], str):
            raise AgentDeployError(prompt_ref, "frontmatter field 'icon' must be a string")
        icon = meta["icon"].strip()

    description = _opt_string(meta, "description", prompt_ref) or declared_name
    if "keep_coding_instructions" in meta and "keep-coding-instructions" in meta:
        raise AgentDeployError(prompt_ref, "specify only 'keep_coding_instructions', not both spellings")
    keep_key = "keep-coding-instructions" if "keep-coding-instructions" in meta else "keep_coding_instructions"
    keep_coding = _bool_field(meta, keep_key, prompt_ref, default=False)
    retired = _bool_field(meta, "retired", prompt_ref, default=False)
    visible = _bool_field(meta, "visible", prompt_ref, default=True)
    modules = _paths(meta, "modules", prompt_ref)
    commands = _commands(meta, prompt_ref, allow_procedure=True)
    mcp_servers = meta.get("mcp_servers")
    if mcp_servers is not None and not isinstance(mcp_servers, dict):
        raise AgentDeployError(prompt_ref, "frontmatter field 'mcp_servers' must be a mapping when present")

    return AgentSpec(
        name=declared_name,
        icon=icon,
        description=description,
        keep_coding_instructions=keep_coding,
        retired=retired,
        visible=visible,
        owner_project=owner_project,
        owner_folder=owner_folder,
        bundle=bundle,
        bundle_folder=bundle_folder,
        bundle_ref=bundle_ref,
        prompt_path=prompt_path,
        prompt_ref=prompt_ref,
        modules=modules,
        commands=commands,
        mcp_servers=mcp_servers,
        raw_frontmatter=meta,
    )


def discover_agents(
    project_folders: Mapping[str, str | Path],
    *,
    strict: bool = True,
) -> dict[str, AgentSpec]:
    """Scan `<Project>/instructions/<bundle>/agents/*.md` across registered projects.

    Returns `{agent_name: AgentSpec}` in deterministic order. Global name
    uniqueness (NFC + casefold) is always enforced.
    """
    specs: dict[str, AgentSpec] = {}
    used_names: dict[str, str] = {}
    for project_name in sorted(project_folders, key=lambda n: normalize_path(n)):
        project_folder = Path(project_folders[project_name])
        instructions_dir = project_folder / "instructions"
        if instructions_dir.is_symlink() or not instructions_dir.is_dir():
            continue
        try:
            bundles = sorted(
                (entry for entry in os.scandir(instructions_dir)
                 if not entry.name.startswith(".") and entry.is_dir(follow_symlinks=False)),
                key=lambda e: e.name,
            )
        except OSError:
            if strict:
                raise
            continue
        for bundle_entry in bundles:
            bundle_folder = Path(bundle_entry.path)
            agents_dir = bundle_folder / "agents"
            if agents_dir.is_symlink() or not agents_dir.is_dir():
                continue
            try:
                agent_files = sorted(
                    (Path(e.path) for e in os.scandir(agents_dir)
                     if not e.name.startswith(".") and e.name.endswith(".md") and not e.name.endswith("-calibration.md")),
                    key=lambda p: p.name,
                )
            except OSError:
                if strict:
                    raise
                continue
            for agent_file in agent_files:
                try:
                    spec = parse_agent_file(
                        agent_file,
                        normalize_path(project_name),
                        project_folder,
                        normalize_path(bundle_entry.name),
                        bundle_folder,
                    )
                    _unique(spec.name, spec.prompt_ref, used_names)
                except AgentDeployError:
                    if strict:
                        raise
                    continue
                specs[spec.name] = spec
    return specs


def find_agent(name: str, project_folders: Mapping[str, str | Path]) -> AgentSpec:
    """Locate one agent by name across all bundles, enforcing strict validation on it and any duplicate."""
    wanted = unicodedata.normalize("NFC", name.strip()).casefold()
    matches: list[AgentSpec] = []
    for project_name in sorted(project_folders, key=lambda n: normalize_path(n)):
        project_folder = Path(project_folders[project_name])
        instructions_dir = project_folder / "instructions"
        if instructions_dir.is_symlink() or not instructions_dir.is_dir():
            continue
        try:
            bundles = sorted(
                (entry for entry in os.scandir(instructions_dir)
                 if not entry.name.startswith(".") and entry.is_dir(follow_symlinks=False)),
                key=lambda e: e.name,
            )
        except OSError:
            continue
        for bundle_entry in bundles:
            bundle_folder = Path(bundle_entry.path)
            agents_dir = bundle_folder / "agents"
            if agents_dir.is_symlink() or not agents_dir.is_dir():
                continue
            try:
                entries = sorted(
                    (Path(e.path) for e in os.scandir(agents_dir)
                     if not e.name.startswith(".") and e.name.endswith(".md") and not e.name.endswith("-calibration.md")),
                    key=lambda p: p.name,
                )
            except OSError:
                continue
            for agent_file in entries:
                if unicodedata.normalize("NFC", agent_file.stem).casefold() == wanted:
                    matches.append(
                        parse_agent_file(
                            agent_file,
                            normalize_path(project_name),
                            project_folder,
                            normalize_path(bundle_entry.name),
                            bundle_folder,
                        )
                    )
    if not matches:
        raise AgentDeployError(f"agent:{name}", f"unknown Duet agent {name!r}")
    if len(matches) > 1:
        raise AgentDeployError(
            matches[1].prompt_ref,
            f"destination name {matches[1].name!r} conflicts with {matches[0].prompt_ref}",
        )
    return matches[0]


@dataclass
class _CompiledModule:
    name: str
    ref: str
    banner_ref: str
    staged_dir: Path
    read_when: str | None
    commands: list[dict[str, str]]
    requires: list[str]
    origin: str = ""


def _make_resolver(
    repos_path: Path | None,
    project_folders: Mapping[str, str | Path],
    specs: Iterable[AgentSpec] = (),
):
    """Resolve alpha paths, reading the prompts of `specs` from the files discovery found.

    An address is compared in NFC, but a file name keeps the form it was written
    in. On a disk that tells NFC and NFD apart (Linux, Windows), a prompt found by
    listing its folder may not be reachable through its own address again.
    """
    known = {canonical_at_path(spec.prompt_ref): spec.prompt_path for spec in specs}

    def resolve(ref: str) -> Path:
        path = known.get(canonical_at_path(ref)) or resolve_at_path(ref, repos_path, project_folders)
        if path is None or not path.exists():
            raise AgentDeployError(ref, "source does not exist or is outside its alpha-path root")
        return path
    return resolve


def _check_literal(ref: str, body: str) -> None:
    """A module read in place reaches the agent as written: refuse what only Mustache would expand."""
    try:
        tokens = list(tokenize(body))
    except (ChevronError, IndexError, ValueError) as exc:
        raise AgentDeployError(ref, f"BB reads modules in place and renders no templates: invalid Mustache syntax: {exc}") from exc
    for tag, name in tokens:
        if tag != "literal":
            raise AgentDeployError(
                ref,
                f"BB reads modules in place and renders no templates; remove the Mustache {tag} tag {name!r}",
            )


def _stage_one_module(
    ref: str,
    src: Path,
    dst: Path | None,
    templates: Templates,
    *,
    for_agent_catalog: bool,
) -> _CompiledModule:
    """Check one module or skill and, given `dst`, stage its copy there.

    Without `dst` the module is read in place (BB): its `main.md` must be
    plain Markdown, and the result points at the source directory.
    """
    if src.is_symlink() or not src.is_dir():
        raise AgentDeployError(ref, "expected a module or skill directory, not a file or symlink")
    name = normalize_path(src.name)
    main_file = src / "main.md"
    skill_file = src / "SKILL.md"
    has_main = main_file.is_file() or main_file.is_symlink()
    has_skill = skill_file.is_file() or skill_file.is_symlink()
    if has_main and has_skill:
        raise AgentDeployError(ref, "directory cannot contain both main.md and SKILL.md")
    if not has_main and not has_skill:
        expected = "main.md or SKILL.md" if for_agent_catalog else "SKILL.md"
        raise AgentDeployError(ref, f"missing {expected}")

    if has_main:
        main_ref = f"{ref}/main.md"
        if main_file.is_symlink():
            raise AgentDeployError(main_ref, "symlinks in a skill or module source are not supported")
        meta, body = frontmatter(templates.text(main_ref), main_ref)
        declared_name = _opt_string(meta, "name", main_ref)
        if declared_name is not None and normalize_path(declared_name) != name:
            raise AgentDeployError(main_ref, f"frontmatter 'name' {declared_name!r} must match directory name {name!r}")
        description = _opt_string(meta, "description", main_ref)
        read_when = _opt_string(meta, "read_when", main_ref)
        if not description and not read_when:
            raise AgentDeployError(
                main_ref,
                "missing or invalid required frontmatter field 'read_when' or 'description'; expected a non-empty string",
            )
        commands = _commands(meta, main_ref, allow_procedure=False)
        requires = _paths(meta, "requires", main_ref)
        if dst is None:
            _check_literal(main_ref, body)
        else:
            modules_root = ".duet/modules" if for_agent_catalog else ".agents/skills"
            module_ctx = {
                "duet": {
                    "module_dir": f"{modules_root}/{name}",
                    "modules_root": modules_root,
                }
            }
            body = templates.render(main_ref, module_ctx, body_only=True)
        if not body.strip():
            raise AgentDeployError(main_ref, "empty module body")

        _copy_tree(
            src,
            dst,
            ref,
            SKILL_EXCLUDED_DIRS,
            keep_empty=True,
            skip_root_files=frozenset({"main.md"}),
            skip_root_dirs=frozenset({"parts", "spec"}),
        )
        if dst is not None:
            skill_desc = description or read_when or name
            rendered_skill = (
                f"---\n"
                f"name: {json.dumps(name, ensure_ascii=False)}\n"
                f"description: {json.dumps(skill_desc, ensure_ascii=False)}\n"
                f"---\n"
                f"{body if body.startswith(chr(10)) else chr(10) + body}"
            )
            (dst / "SKILL.md").write_text(rendered_skill, encoding="utf-8")
        return _CompiledModule(
            name=name,
            ref=ref,
            banner_ref=main_ref,
            staged_dir=dst if dst is not None else src,
            read_when=read_when or description,
            commands=commands,
            requires=requires,
        )

    # Raw SKILL.md (never passed through Mustache).
    skill_ref = f"{ref}/SKILL.md"
    if skill_file.is_symlink():
        raise AgentDeployError(skill_ref, "symlinks in a skill or module source are not supported")
    read_when_val: str | None = None
    commands_val: list[dict[str, str]] = []
    requires_val: list[str] = []
    try:
        raw_text = skill_file.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        if for_agent_catalog:
            raise AgentDeployError(skill_ref, "a module must contain UTF-8 text") from exc
        raw_text = None
    except OSError as exc:
        raise AgentDeployError(skill_ref, f"cannot read SKILL.md: {exc}") from exc
    if raw_text is not None:
        templates.dependencies.add(canonical(ref))
        try:
            meta, body = frontmatter(raw_text, skill_ref)
        except AgentDeployError:
            if for_agent_catalog:
                raise
            meta, body = {}, raw_text
        if for_agent_catalog:
            if not body.strip():
                raise AgentDeployError(skill_ref, "empty module body")
            desc = _opt_string(meta, "description", skill_ref)
            rw = _opt_string(meta, "read_when", skill_ref)
            if not desc and not rw:
                raise AgentDeployError(
                    skill_ref,
                    "missing required frontmatter field 'description' or 'read_when' for agent module",
                )
            read_when_val = rw or desc
        if isinstance(meta, dict):
            if "requires" in meta:
                requires_val = _paths(meta, "requires", skill_ref)
            if "commands" in meta and for_agent_catalog:
                commands_val = _commands(meta, skill_ref, allow_procedure=False)

    _copy_tree(src, dst, ref, SKILL_EXCLUDED_DIRS, keep_empty=True)
    return _CompiledModule(
        name=name,
        ref=ref,
        banner_ref=ref,
        staged_dir=dst if dst is not None else src,
        read_when=read_when_val,
        commands=commands_val,
        requires=requires_val,
    )


def _cell(text: str) -> str:
    return " ".join(text.splitlines()).replace("|", "\\|").strip()


def _format_call(raw: str) -> str:
    if "`" in raw:
        return raw.strip()
    parts = [part.strip() for part in raw.split(",") if part.strip()]
    return ", ".join(f"`{part}`" for part in parts) if parts else raw.strip()


def _claimed_command_tokens(raw_call: str) -> set[str]:
    cleaned = raw_call.replace("`", "")
    return {
        unicodedata.normalize("NFC", token.strip()).casefold()
        for token in cleaned.split(",")
        if token.strip()
    }


# One command under two names. Every agent has it; an agent or module may answer it its own way.
_HELP_ALIASES = ("!help", "!памятка")
_HELP_SUMMARY = (
    "Show the person a short card: what to bring you, your commands, "
    "and where the current work stands. Read only."
)


def _with_help_aliases(call: str) -> str:
    """`call` with both names of the help command if it declares either one."""
    declared = _claimed_command_tokens(call)
    missing = [alias for alias in _HELP_ALIASES if not _claimed_command_tokens(alias) & declared]
    if len(missing) == len(_HELP_ALIASES):
        return call
    quote = "`" if "`" in call else ""
    return ", ".join([call, *(f"{quote}{alias}{quote}" for alias in missing)])


def _render_catalog(
    modules: list[_CompiledModule], spec: AgentSpec, *, in_place: bool
) -> str:
    def procedure(mod: _CompiledModule) -> str:
        return f"`{mod.name}`" if in_place else f"`.duet/modules/{mod.name}/SKILL.md`"

    explicit_rows: list[tuple[str, str, str]] = []
    claimed: dict[str, str] = {}

    def claim(call: str, source: str) -> None:
        for token in sorted(_claimed_command_tokens(call)):
            if token in claimed:
                raise AgentDeployError(
                    spec.prompt_ref,
                    f"duplicate command: {token} in {claimed[token]} and {source}. "
                    "Each command and alias must have one owner in this environment.",
                )
            claimed[token] = source

    for mod in modules:
        proc = procedure(mod)
        for cmd in mod.commands:
            call = _with_help_aliases(cmd["call"])
            claim(call, mod.origin)
            explicit_rows.append((_format_call(call), cmd["summary"], proc))
    for cmd in spec.commands:
        call = _with_help_aliases(cmd["call"])
        claim(call, spec.prompt_ref)
        explicit_rows.append((_format_call(call), cmd["summary"], cmd.get("procedure", "—")))

    cmd_rows: list[tuple[str, str, str]] = []
    if not _claimed_command_tokens(_HELP_ALIASES[0]) & claimed.keys():
        cmd_rows.append((_format_call(", ".join(_HELP_ALIASES)), _HELP_SUMMARY, "—"))
    cmd_rows.extend(explicit_rows)

    lines: list[str] = []
    if modules:
        lines += [
            "## Modules and commands",
            "",
            (
                "When a module applies, run `bb duet load-module <bundle>:<module>` with its full name from the catalog. "
                "It returns a file map. Read the entire entry file in order, in chunks if needed, before acting. "
                "Follow it to any supporting files. Run module scripts with the listed `bb duet run` commands."
                if in_place else
                "Paths are relative to your working directory. Read a module when its work comes up."
            ),
            "",
            "| Module | Read when |",
            "|---|---|",
            *(
                f"| {procedure(mod)} | {_cell(mod.read_when or mod.name)} |"
                for mod in modules
            ),
            "",
            "### Commands",
        ]
    else:
        lines += ["## Commands"]

    lines += [
        "",
        "| Command | What it does | Procedure |",
        "|---|---|---|",
        *(f"| {_cell(call)} | {_cell(summary)} | {_cell(proc)} |" for call, summary, proc in cmd_rows),
    ]
    return "\n".join(lines)


def build_agent_bundle(
    spec: AgentSpec,
    repos_path: Path | None,
    project_folders: Mapping[str, str | Path],
    stage: Path,
    *,
    workspace_modules: list[str] | None = None,
) -> AgentBuild:
    """Compile `spec` for a project folder: its modules are rendered and copied into `stage`. No client writes."""
    modules_root = stage / "modules"
    modules_root.mkdir(parents=True, exist_ok=True)
    return _build(spec, repos_path, project_folders, workspace_modules, modules_root)


def build_agent_environment(
    spec: AgentSpec,
    repos_path: Path | None,
    project_folders: Mapping[str, str | Path],
    *,
    workspace_modules: list[str] | None = None,
) -> AgentBuild:
    """Compile `spec` for a BB agent environment, its modules read in place. Writes nothing.

    Each module is checked where it lies and named `bundle:module`; the build
    records its alpha path for the environment's `.duet/modules.json`.
    """
    return _build(spec, repos_path, project_folders, workspace_modules, None)


def _build(
    spec: AgentSpec,
    repos_path: Path | None,
    project_folders: Mapping[str, str | Path],
    workspace_modules: list[str] | None,
    modules_root: Path | None,
) -> AgentBuild:
    in_place = modules_root is None
    resolve = _make_resolver(repos_path, project_folders, [spec])
    templates = Templates(resolve)
    templates.dependencies.add(spec.prompt_ref)
    compiled = _stage_module_closure(
        [*spec.modules, *(workspace_modules or [])], resolve, templates, modules_root
    )

    catalog = _render_catalog(compiled, spec, in_place=in_place)
    agent_ctx = {
        **spec.raw_frontmatter,
        "name": spec.name,
        "icon": spec.icon,
        "description": spec.description,
        "keep_coding_instructions": spec.keep_coding_instructions,
        "retired": spec.retired,
        "visible": spec.visible,
    }
    prompts: dict[str, str] = {}
    for provider in PROVIDERS:
        provider_flags = {p: (p == provider) for p in PROVIDERS}
        duet_ctx: dict = {"catalog": catalog, "provider": provider_flags}
        if not in_place:
            duet_ctx["modules_root"] = ".duet/modules"
        context = {"agent": agent_ctx, "duet": duet_ctx, "provider": provider_flags}
        prompt = templates.render(spec.prompt_ref, context)
        # A module supplied by a project must also be discoverable by a
        # minimal agent that has no modules or catalog slot of its own.
        if in_place and compiled and catalog not in prompt:
            prompt = f"{prompt.rstrip()}\n\n{catalog}\n"
        prompts[provider] = prompt

    return AgentBuild(
        spec=spec,
        prompt_ref=spec.prompt_ref,
        prompts=prompts,
        modules=[(mod.name, mod.staged_dir, mod.banner_ref) for mod in compiled],
        dependencies=set(templates.dependencies),
        module_sources={mod.name: mod.ref for mod in compiled} if in_place else {},
    )


def stage_standalone_skills(
    skill_refs: list[str],
    stage: Path,
    repos_path: Path | None,
    project_folders: Mapping[str, str | Path],
    *,
    strict: bool = False,
    warnings: list[str] | None = None,
) -> tuple[list[tuple[str, Path, str]], set[str]]:
    """Stage standalone skills (`SKILL.md` or universal `main.md` modules) with transitive `requires` closure."""
    resolve = _make_resolver(repos_path, project_folders)
    templates = Templates(resolve)
    skills_root = stage / "skills"
    skills_root.mkdir(parents=True, exist_ok=True)

    staged: list[tuple[str, Path, str]] = []
    seen_resolved: set[Path] = set()
    by_name: dict[str, tuple[str, Path]] = {}

    def visit(raw_ref: str, *, from_requires: str | None = None) -> None:
        try:
            ref = canonical(raw_ref)
        except AgentDeployError:
            if strict or from_requires is not None:
                raise
            if warnings is not None:
                warnings.append(f"skills: invalid or unresolvable @-path: {raw_ref}")
            return

        src = resolve_at_path(ref, repos_path, project_folders)
        if src is None:
            if strict or from_requires is not None:
                raise AgentDeployError(ref, "source does not exist or is outside its alpha-path root")
            if warnings is not None:
                warnings.append(f"skills: invalid or unresolvable @-path: {raw_ref}")
            return
        if src.is_symlink() or not src.is_dir():
            if strict or from_requires is not None:
                raise AgentDeployError(ref, "expected a directory, not a file or symlink")
            if warnings is not None:
                warnings.append(f"skills: not a directory: {raw_ref} ({src})")
            return

        resolved_src = src.resolve()
        if resolved_src in seen_resolved:
            return

        name = normalize_path(src.name)
        key = unicodedata.normalize("NFC", name).casefold()
        if key in _RESERVED_MODULE_NAMES:
            if strict or from_requires is not None:
                raise AgentDeployError(ref, f"reserved deploy-name {name!r}")
            if warnings is not None:
                warnings.append(f"skills: reserved deploy-name '{name}': {raw_ref}; skipping")
            return

        if key in by_name:
            prev_ref, prev_resolved = by_name[key]
            if prev_resolved == resolved_src:
                return
            if strict or from_requires is not None:
                raise AgentDeployError(ref, f"destination name {name!r} conflicts with {prev_ref}")
            if warnings is not None:
                warnings.append(
                    f"skills: deploy-name collision '{name}': {raw_ref} would overwrite {prev_ref}; skipping"
                )
            return

        has_main = (src / "main.md").is_file() or (src / "main.md").is_symlink()
        has_skill = (src / "SKILL.md").is_file() or (src / "SKILL.md").is_symlink()
        if not has_main and not has_skill:
            if strict or from_requires is not None:
                raise AgentDeployError(ref, "missing SKILL.md or main.md")
            if warnings is not None:
                warnings.append(f"skills: missing SKILL.md: {raw_ref}")
            return

        seen_resolved.add(resolved_src)
        by_name[key] = (raw_ref, resolved_src)
        templates.dependencies.add(ref)
        mod = _stage_one_module(ref, src, skills_root / name, templates, for_agent_catalog=False)
        staged.append((mod.name, mod.staged_dir, mod.banner_ref))
        for req_ref in mod.requires:
            visit(req_ref, from_requires=mod.banner_ref)

    for entry in skill_refs:
        visit(entry)

    return staged, set(templates.dependencies)


def collect_agent_dependencies(
    spec: AgentSpec,
    repos_path: Path | None,
    project_folders: Mapping[str, str | Path],
    *,
    workspace_modules: list[str] | None = None,
) -> set[str]:
    """Trace a single agent and the modules its workspace adds."""
    return collect_dependencies([spec], repos_path, project_folders, workspace_modules or [])


def collect_dependencies(
    specs: Iterable[AgentSpec],
    repos_path: Path | None,
    project_folders: Mapping[str, str | Path],
    modules: Iterable[str],
) -> set[str]:
    """Trace all roots in one pass, reading shared dependencies only once.

    Walks Mustache partial chains (from `spec.prompt_ref` and module `main.md` templates)
    and transitive module `requires:` edges, surviving Mustache syntax or variable errors
    so bundle pre-flight always knows whether a broken agent depends on a given bundle.
    """
    specs = list(specs)
    resolve = _make_resolver(repos_path, project_folders, specs)
    deps: set[str] = set()
    visited_templates: set[str] = set()
    visited_modules: set[str] = set()

    def walk_template(raw_ref: str) -> None:
        try:
            ref = canonical(raw_ref) if raw_ref.startswith("@") else raw_ref
        except AgentDeployError:
            deps.add(raw_ref)
            return
        if ref in visited_templates:
            return
        visited_templates.add(ref)
        deps.add(ref)
        try:
            path = resolve(ref)
        except AgentDeployError:
            return
        if path.is_symlink() or not path.is_file():
            return
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            return
        try:
            _, body = frontmatter(text, ref)
        except AgentDeployError:
            body = text
        partial_names: list[str] = []
        try:
            for tag, val in tokenize(body):
                if tag == "partial" and isinstance(val, str):
                    partial_names.append(val)
        except (ChevronError, IndexError, ValueError):
            partial_names.extend(m.group(1) for m in _PARTIAL_FALLBACK_RE.finditer(body))
        for part_name in partial_names:
            try:
                child_ref = include_ref(ref, part_name)
            except AgentDeployError:
                continue
            walk_template(child_ref)

    def walk_module(raw_ref: str) -> None:
        try:
            ref = canonical(raw_ref)
        except AgentDeployError:
            deps.add(raw_ref)
            return
        if ref in visited_modules:
            return
        visited_modules.add(ref)
        deps.add(ref)
        src = resolve_at_path(ref, repos_path, project_folders)
        if src is None or src.is_symlink() or not src.is_dir():
            return
        entry = src / "main.md" if (src / "main.md").is_file() else (src / "SKILL.md" if (src / "SKILL.md").is_file() else None)
        if entry is None or entry.is_symlink():
            return
        entry_ref = f"{ref}/{entry.name}"
        if entry.name == "main.md":
            walk_template(entry_ref)
        try:
            meta, _ = frontmatter(entry.read_text(encoding="utf-8"), entry_ref)
        except (OSError, UnicodeError, AgentDeployError):
            return
        raw_reqs = meta.get("requires") if isinstance(meta, dict) else None
        if isinstance(raw_reqs, list):
            for item in raw_reqs:
                if isinstance(item, str) and item.strip():
                    walk_module(item.strip())

    for spec in specs:
        deps.add(spec.bundle_ref)
        walk_template(spec.prompt_ref)
        for mod_ref in spec.modules:
            walk_module(mod_ref)
    for mod_ref in modules:
        walk_module(mod_ref)
    return deps


def _stage_module_closure(
    refs: list[str],
    resolve,
    templates: Templates,
    modules_root: Path | None,
) -> list[_CompiledModule]:
    """Check `refs` and the modules they require, transitively, as one agent's catalog.

    With `modules_root` (a project folder) each module is staged there under
    its own name. Without it (BB) modules are read in place and named
    `bundle:module`. One name from one source enters once; one name from two
    sources, or a reserved name, is refused, naming the module that required it.
    """
    used_names = dict(_RESERVED_MODULE_NAMES)
    resolved_by_key: dict[str, Path] = {}
    compiled: list[_CompiledModule] = []

    bundles: dict[str, str] = {}

    def visit(raw_ref: str, *, required_by: str | None = None) -> None:
        ref = canonical(raw_ref)
        src = resolve(ref)
        resolved_src = src.resolve()
        name = normalize_path(src.name)
        destination = modules_root / name if modules_root is not None else None
        if modules_root is None:
            parts = ref.split("/")
            if len(parts) != 5 or parts[1] != "instructions" or parts[3] != "modules":
                raise AgentDeployError(ref, "expected @Project/instructions/<bundle>/modules/<module>")
            bundle = parts[2]
            if not _AGENT_NAME_RE.fullmatch(bundle) or not _AGENT_NAME_RE.fullmatch(name):
                raise AgentDeployError(ref, "invalid bundle or module name; use letters, numbers, underscores, dots or dashes")
            parent = "/".join(parts[:3])
            other = bundles.setdefault(bundle.casefold(), parent)
            if other != parent:
                raise AgentDeployError(ref, f"duplicate instruction bundle {bundle!r}: {other} and {parent}")
            name = f"{bundle}:{name}"
        key = unicodedata.normalize("NFC", name).casefold()
        if key in _RESERVED_MODULE_NAMES:
            raise AgentDeployError(ref, f"destination name {name!r} conflicts with {_RESERVED_MODULE_NAMES[key]}")
        if key in resolved_by_key:
            if resolved_by_key[key] == resolved_src:
                templates.dependencies.add(ref)
                return
            origin = f" (required by {required_by})" if required_by else ""
            raise AgentDeployError(ref, f"destination name {name!r}{origin} conflicts with {used_names[key]}")
        used_names[key] = ref
        resolved_by_key[key] = resolved_src
        templates.dependencies.add(ref)
        mod = _stage_one_module(ref, src, destination, templates, for_agent_catalog=True)
        mod.name = name
        mod.origin = f"{required_by} -> {ref}" if required_by else ref
        compiled.append(mod)
        for req_ref in mod.requires:
            visit(req_ref, required_by=mod.origin)

    for ref in refs:
        visit(ref)
    return compiled


def check_modules(
    refs: list[str],
    repos_path: Path | None,
    project_folders: Mapping[str, str | Path],
) -> None:
    """Check each module of `refs` in place with the modules it requires, as a BB agent gets it. Writes nothing.

    Check each module with its own dependencies. Only modules that end up
    in the same environment compete for command names.
    """
    resolve = _make_resolver(repos_path, project_folders)
    for ref in refs:
        _stage_module_closure([ref], resolve, Templates(resolve), None)
