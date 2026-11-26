"""Build a workspace agent in a private staging directory, without client writes."""

from __future__ import annotations

import re
import shutil
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from normalization import normalize_path
from .agent_templates import AgentDeployError, Templates, canonical, frontmatter
from .at_paths import parse_at_path, resolve_at_path
from .skill_files import DEV_CACHE_DIRS, SKILL_EXCLUDED_DIRS


@dataclass
class AgentBuild:
    prompt_ref: str
    prompt: str
    skills: list[tuple[str, Path, str]]


def _string(data, key, ref, *, field="field"):
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise AgentDeployError(ref, f"missing or invalid required {field} {key!r}; expected a non-empty string")
    return value


def _paths(data, key, ref):
    value = data.get(key, [])
    if not isinstance(value, list) or not all(isinstance(s, str) and s.strip() for s in value):
        raise AgentDeployError(ref, f"{key!r} must be a list of alpha paths")
    return [canonical(s) for s in value]


def _unique(name, ref, used):
    key = unicodedata.normalize("NFC", name).casefold()
    if key in used:
        raise AgentDeployError(ref, f"destination name {name!r} conflicts with {used[key]}")
    used[key] = ref


def _copy_tree(src, dst, ref, excluded_dirs, *, keep_empty=False, conflict=None):
    """Copy regular files only; module asset directories are created on demand."""
    if src.is_symlink() or not src.is_dir():
        raise AgentDeployError(ref, "expected a directory, not a file or symlink")
    if keep_empty:
        dst.mkdir(parents=True, exist_ok=True)
    names = {}
    try:
        for child in sorted(src.iterdir()):
            target = dst / child.name
            child_ref = f"{ref}/{child.name}"
            if child.name in excluded_dirs and child.is_dir():
                continue
            _unique(child.name, child_ref, names)
            if child.is_symlink():
                raise AgentDeployError(child_ref, "symlinks in a skill source are not supported")
            if child.is_dir():
                _copy_tree(child, target, child_ref, excluded_dirs, keep_empty=keep_empty, conflict=conflict)
            elif child.is_file():
                if conflict:
                    raise AgentDeployError(child_ref, f"asset destination conflicts with {conflict}")
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(child, target)
            else:
                raise AgentDeployError(child_ref, "expected a regular file")
    except OSError as exc:
        raise AgentDeployError(ref, f"cannot stage source tree: {exc}") from exc


def build_agent(raw, manifest_ref, repos_path, workspace_folders, stage) -> AgentBuild:
    if not isinstance(raw, dict):
        raise AgentDeployError(manifest_ref, "'agent' must be an object")
    _string(raw, "name", manifest_ref)
    home = parse_at_path(canonical(_string(raw, "workspace", manifest_ref)))
    if home.rest or not any(normalize_path(n) == normalize_path(home.head) for n in workspace_folders):
        raise AgentDeployError(manifest_ref, "'agent.workspace' must name a registered workspace")
    prompt_ref = canonical(_string(raw, "sysprompt", manifest_ref))
    boot = raw.get("boot-skill")
    if not isinstance(boot, dict):
        raise AgentDeployError(manifest_ref, "'agent.boot-skill' must be an object")
    boot_ref = canonical(_string(boot, "path", manifest_ref))

    def resolve(ref):
        path = resolve_at_path(ref, repos_path, workspace_folders)
        if path is None or not path.exists():
            raise AgentDeployError(ref, "source does not exist or is outside its alpha-path root")
        return path

    templates = Templates(resolve)
    boot_file = Path(boot_ref.rsplit("/", 1)[-1])
    boot_name = boot_file.stem
    if (boot_file.suffix != ".md" or len(boot_name) > 64
            or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", boot_name)):
        raise AgentDeployError(boot_ref, "expected <skill-name>.md: 1–64 lowercase letters, digits and single internal hyphens")
    skill_names = {".pruned": "Duet's reserved backup directory"}
    _unique(boot_name, boot_ref, skill_names)
    root = stage / boot_name
    root.mkdir()
    skills = [(boot_name, root, boot_ref)]
    for ref in _paths(raw, "skills", manifest_ref):
        src = resolve(ref)
        _unique(src.name, ref, skill_names)
        if not (src / "SKILL.md").is_file():
            raise AgentDeployError(ref, "missing SKILL.md")
        _copy_tree(src, stage / src.name, ref, SKILL_EXCLUDED_DIRS, keep_empty=True)
        skills.append((src.name, stage / src.name, ref))

    modules, rows, names = [], [], {}
    for ref in _paths(boot, "modules", manifest_ref):
        module = resolve(ref)
        name = module.name
        _unique(name, ref, names)
        main = ref + "/main.md"
        meta, _ = frontmatter(templates.text(main), main)
        when = _string(meta, "read_when", main, field="frontmatter field")
        rows.append({"name": name, "path": f"references/{name}.md", "read_when": when})
        modules.append((ref, module, main))

    context = {"agent": raw, "boot_modules": rows}
    for (ref, module, main), row in zip(modules, rows):
        body = templates.render(main, context, body_only=True)
        if not body.strip():
            raise AgentDeployError(main, "empty module body")
        target = root / row["path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f"<!-- AUTO-GENERATED by Duet from {main} — edit the source, not this file -->\n{body}",
                          encoding="utf-8")
        for kind in ("references", "scripts"):
            src = module / kind
            if src.exists() or src.is_symlink():
                # Empty asset trees have no target and therefore cannot collide.
                key = unicodedata.normalize("NFC", row["name"]).casefold()
                conflict = names.get(key[:-3]) if kind == "references" and key.endswith(".md") else None
                _copy_tree(src, root / kind / row["name"], ref + "/" + kind, DEV_CACHE_DIRS, conflict=conflict)

    skill = templates.render(boot_ref, context)
    head, body = frontmatter(skill, boot_ref)
    if head.get("name") != boot_name:
        raise AgentDeployError(boot_ref, f"frontmatter 'name' must match the filename stem {boot_name!r}")
    _string(head, "description", boot_ref, field="frontmatter field")
    if not body.strip():
        raise AgentDeployError(boot_ref, "empty boot skill body")
    (root / "SKILL.md").write_text(skill, encoding="utf-8")
    prompt = templates.render(prompt_ref, context)
    return AgentBuild(prompt_ref, prompt, skills)
