"""Check bundle identity across an installation, not just one agent's catalog."""

from collections.abc import Mapping
from pathlib import Path

from .agent_build import collect_dependencies, discover_agents
from .agent_templates import AgentDeployError
from .manifest import read_manifest


def installed_bundles(
    project_folders: Mapping[str, str | Path],
    repos_path: Path | None,
    *,
    target: str | None = None,
) -> set[str]:
    """Return canonical bundle roots, rejecting ambiguous names before deployment.

    Agents and project declarations are installation roots. A library with no
    agents enters the installation through an import (including a transitive
    one) or an explicit bundle deploy. A dormant snapshot is not an import.
    """
    specs = discover_agents(project_folders)
    modules = []
    for folder in project_folders.values():
        manifest = read_manifest(folder)
        if manifest:
            modules.extend(manifest.modules or [])
            modules.extend(manifest.skills or [])

    sources = collect_dependencies(specs.values(), repos_path, project_folders, modules)
    if target:
        sources.add(target)
    roots: dict[str, str] = {}
    for source in sorted(sources):
        parts = source.split("/", 4)
        if len(parts) < 3 or parts[1] != "instructions" or parts[0][1:] not in project_folders:
            continue
        root = "/".join(parts[:3])
        name = parts[2]
        owner = roots.setdefault(name.casefold(), root)
        if owner != root:
            raise AgentDeployError(
                root,
                f"duplicate instruction bundle {name!r}: {owner} and {root}. "
                "Bundle names must be unique across projects. Rename one and update its imports.",
            )
    return set(roots.values())
