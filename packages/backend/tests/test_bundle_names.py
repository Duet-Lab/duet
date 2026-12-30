"""A lookup in one agent's catalog cannot reveal collisions in separate projects."""

import pytest

from duet.core.scanner import Scanner
from duet.core.services.agent_templates import AgentDeployError
from duet.core.services.bundle_names import installed_bundles
from duet.core.services.orientation import OrientationService
from tests.fixtures import ManifestBuilder
from tests.test_agent_deploy import put


def agent(folder, bundle, name, *, module=None, body="Hello"):
    imports = f'modules: ["{module}"]\n' if module else ""
    put(folder / "instructions" / bundle / "agents" / f"{name}.md",
        f"---\nname: {name}\n{imports}---\n{body}\n")


def library(folder, bundle, name, *, requires=None):
    deps = f'requires: ["{requires}"]\n' if requires else ""
    put(folder / "instructions" / bundle / "modules" / name / "main.md",
        f"---\nread_when: needed\n{deps}---\nInstructions.\n")


def test_shared_library_is_one_bundle_and_an_unreferenced_snapshot_is_not_installed(tmp_path):
    left, right = tmp_path / "One", tmp_path / "Two"
    projects = {"One": left, "Two": right}
    library(left, "shared", "item")
    library(right, "shared", "item")
    for name in ("Writer", "Editor"):
        agent(left, "One", name, module="@One/instructions/shared/modules/item")
    assert installed_bundles(projects, None) == {"@One/instructions/One", "@One/instructions/shared"}
    with pytest.raises(AgentDeployError, match="duplicate instruction bundle"):
        installed_bundles(projects, None, target="@Two/instructions/shared")


def test_project_without_open_tabs_and_transitive_library_participate(tmp_path):
    left, right = tmp_path / "One", tmp_path / "Two"
    agent(left, "writer", "Writer", module="@One/instructions/writer/modules/full")
    library(left, "writer", "full", requires="@One/instructions/lib/modules/first")
    library(left, "lib", "first")
    library(right, "LIB", "second")
    ManifestBuilder.workspace(right, "Two", modules=["@Two/instructions/LIB/modules/second"])
    with pytest.raises(AgentDeployError, match="duplicate instruction bundle") as err:
        installed_bundles({"One": left, "Two": right}, None)
    assert "@One/instructions/lib" in str(err.value)
    assert "@Two/instructions/LIB" in str(err.value)


def test_part_only_libraries_and_declared_skills_are_not_invisible(tmp_path):
    left, right = tmp_path / "One", tmp_path / "Two"
    agent(left, "writer", "Writer", body="{{> @One/instructions/lib/parts/TXT-body.md}}")
    put(left / "instructions/lib/parts/TXT-body.md", "Part.")
    library(right, "lib", "notes")
    ManifestBuilder.workspace(right, "Two", skills=["@Two/instructions/lib/modules/notes"])
    with pytest.raises(AgentDeployError, match="duplicate instruction bundle"):
        installed_bundles({"One": left, "Two": right}, None)


@pytest.mark.parametrize("target", ["Solo", "@One", "@One/instructions/base"])
def test_installation_collision_blocks_even_an_unrelated_target_before_writes(
    target, db, duet_data_builder, monkeypatch,
):
    builder = duet_data_builder
    builder.add_root_workspace("One", meta=True)
    builder.add_root_workspace("Two")
    builder.build(monkeypatch)
    left, right = (builder.get_root_workspace_path(i) for i in range(2))
    ManifestBuilder.workspace(left, "One", meta=True)
    ManifestBuilder.workspace(right, "Two")
    agent(left, "base", "Solo")
    agent(left, "Library", "Writer")
    agent(right, "library", "Other")
    Scanner(db, repos_path=builder.get_repos_path()).scan()
    service = OrientationService(db)
    with pytest.raises(AgentDeployError, match="duplicate instruction bundle") as err:
        service.deploy_instructions(target)
    assert "@One/instructions/Library" in str(err.value)
    assert "@Two/instructions/library" in str(err.value)
    assert not (service.agents_root / "Solo").exists()
    assert not (left / ".duet").exists()
