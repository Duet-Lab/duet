"""A BB agent environment reads its modules in place, each catalog scoped to its agent."""

import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from duet.core.services.agent_build import build_agent_environment, check_modules, find_agent
from duet.core.services.agent_templates import AgentDeployError, AgentInstallError
from duet.core.services.deploy_instructions import deploy_agent_environment


def put(file, data):
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(data, encoding="utf-8")


def index(target):
    return json.loads((target / ".duet/modules.json").read_text(encoding="utf-8"))["modules"]


def files(*roots):
    return {
        p: (p.stat().st_mtime_ns, p.read_bytes())
        for root in roots if root.exists()
        for p in sorted(root.rglob("*")) if p.is_file()
    }


READER = "@Team/instructions/core/modules/reader"
PAPER = "@Team/instructions/core/modules/paper"
OTHER = "@Team/instructions/other/modules/reader"


@pytest.fixture
def lab(tmp_path):
    src = tmp_path / "project"
    folders = {"Team": str(src)}
    core = src / "instructions/core"
    put(core / "agents/A.md", f'---\nname: A\nmodules: ["{READER}"]\n---\n# A\n\n{{{{{{duet.catalog}}}}}}\n')
    put(core / "agents/B.md", "---\nname: B\n---\n# B\n")
    put(core / "modules/reader/main.md",
        f'---\nread_when: reading\nrequires: ["{PAPER}"]\n'
        'commands: [{call: "!read", summary: "Read."}]\n---\nRead `scripts/start.py`.\n')
    put(core / "modules/reader/references/guide.md", "# Guide")
    put(core / "modules/reader/scripts/start.py", "print(10)\n")
    put(core / "modules/paper/SKILL.md", "---\nname: paper\ndescription: Read the paper.\n---\nA {{literal}} paper.\n")
    put(src / "instructions/other/modules/reader/main.md", "---\nread_when: charts\n---\nCharts.\n")

    def deploy(name, target, modules=()):
        spec = find_agent(name, folders)
        return deploy_agent_environment(spec, target, None, folders, workspace_modules=list(modules))

    return src, folders, deploy


def test_modules_are_read_in_place_and_named_in_the_index(lab, tmp_path):
    src, _, deploy = lab
    one, two = tmp_path / "first", tmp_path / "second"
    report = deploy("A", one, [READER])
    assert index(one) == {"core:reader": READER, "core:paper": PAPER}
    assert sorted(report["deployed"]["modules_deployed"]) == ["core:paper", "core:reader"]
    assert not (one / ".duet/modules").exists()
    timestamp = (one / ".duet/modules.json").stat().st_mtime_ns
    deploy("A", one, [READER])
    assert (one / ".duet/modules.json").stat().st_mtime_ns == timestamp
    deploy("B", two, [READER])
    assert index(two) == index(one)
    for env, name in ((one, "A"), (two, "B")):
        for f in (env / ".codex/duet-instructions.md", env / f".claude/agents/{name}.md",
                  env / f".agents/agents/{name}/agent.md"):
            prompt = f.read_text(encoding="utf-8")
            assert prompt.count("!read") == 1
            assert "load_module" not in prompt
            assert ("run `bb duet load-module <bundle>:<module>` with its full name from the catalog. "
                    "It returns a file map.") in prompt
            assert "Read the paper." in prompt
            assert ".duet/modules/" not in prompt
    report = deploy("B", two)
    assert index(two) == {}
    assert report["deployed"]["modules_pruned"] == ["core:paper", "core:reader"]
    assert "!read" not in (two / ".codex/duet-instructions.md").read_text(encoding="utf-8")
    assert index(one)["core:reader"] == READER


def test_nothing_is_copied_and_old_copies_stay(lab, tmp_path):
    src, folders, deploy = lab
    target = tmp_path / "target"
    old_store = tmp_path / "data/modules/0123abcd/reader"
    put(old_store / "SKILL.md", "old shared copy")
    put(target / ".duet/modules/reader/SKILL.md", "old local copy")
    before = files(tmp_path / "data", target / ".duet/modules", src)
    deploy("A", target, [READER])
    assert files(tmp_path / "data", target / ".duet/modules", src) == before
    build = build_agent_environment(find_agent("A", folders), None, folders)
    assert build.module_sources == {"core:reader": READER, "core:paper": PAPER}
    assert [(name, directory) for name, directory, _ in build.modules] == [
        ("core:reader", src / "instructions/core/modules/reader"),
        ("core:paper", src / "instructions/core/modules/paper"),
    ]


def test_distinct_bundles_can_supply_the_same_local_name(lab, tmp_path):
    _, _, deploy = lab
    one = tmp_path / "target"
    deploy("A", one, [OTHER, READER])
    assert index(one) == {"core:reader": READER, "core:paper": PAPER, "other:reader": OTHER}
    prompt = (one / ".codex/duet-instructions.md").read_text(encoding="utf-8")
    assert "`core:reader`" in prompt and "`other:reader`" in prompt


@pytest.mark.parametrize("body", ["Use {{{duet.module_dir}}}.", "{{> @Team/instructions/core/parts/TXT-x.md}}",
                                  "{{#open}} never closed"])
def test_a_template_in_main_md_is_refused(lab, tmp_path, body):
    src, folders, deploy = lab
    put(src / "instructions/core/parts/TXT-x.md", "Part.\n")
    put(src / "instructions/core/modules/reader/main.md", f"---\nread_when: reading\n---\n{body}\n")
    target = tmp_path / "target"
    with pytest.raises(AgentDeployError, match="renders no templates") as err:
        deploy("A", target)
    assert "@Team/instructions/core/modules/reader/main.md" in str(err.value)
    assert not target.exists()
    with pytest.raises(AgentDeployError, match="renders no templates"):
        check_modules([READER], None, folders)


def test_check_modules_checks_in_place_without_writing(lab, tmp_path):
    src, folders, _ = lab
    before = files(src)
    assert check_modules([READER, OTHER], None, folders) is None
    assert files(src) == before
    put(src / "instructions/core/modules/paper/SKILL.md", "---\nname: paper\n---\nNo description.\n")
    with pytest.raises(AgentDeployError, match="description"):
        check_modules([READER], None, folders)


def test_duplicate_command_reports_both_dependency_paths_before_write(lab, tmp_path):
    src, _, deploy = lab
    target = tmp_path / "target"
    deploy("A", target)
    old = (target / ".duet/modules.json").read_bytes()
    put(src / "instructions/other/modules/reader/main.md",
        '---\nread_when: charts\nrequires: ["@Team/instructions/other/modules/extra"]\n---\nCharts.\n')
    put(src / "instructions/other/modules/extra/main.md",
        '---\nread_when: always\ncommands: [{call: "!extra, !READ", summary: "Extra."}]\n---\nExtra.\n')
    with pytest.raises(AgentDeployError, match="duplicate command: !read") as err:
        deploy("A", target, [OTHER])
    for ref in (READER, OTHER, "@Team/instructions/other/modules/extra"):
        assert ref in str(err.value)
    assert (target / ".duet/modules.json").read_bytes() == old


def test_duplicate_bundle_in_one_catalog_names_both_projects(lab, tmp_path):
    _, folders, deploy = lab
    folders["Two"] = str(tmp_path / "second")
    put(tmp_path / "second/instructions/core/modules/extra/main.md", "---\nread_when: other\n---\nExtra.\n")
    target = tmp_path / "target"
    with pytest.raises(AgentDeployError, match="duplicate instruction bundle") as err:
        deploy("A", target, ["@Two/instructions/core/modules/extra"])
    assert "@Two/instructions/core" in str(err.value) and "@Team/instructions/core" in str(err.value)
    assert not target.exists()


def test_a_module_outside_a_bundle_is_refused(lab, tmp_path):
    src, _, deploy = lab
    put(src / "loose/main.md", "---\nread_when: loose\n---\nLoose.\n")
    with pytest.raises(AgentDeployError, match="expected @Project/instructions/<bundle>/modules/<module>"):
        deploy("A", tmp_path / "target", ["@Team/loose"])


def test_concurrent_deploys_write_their_own_index(lab, tmp_path):
    _, _, deploy = lab
    targets = [tmp_path / f"env{i}" for i in range(10)]
    with ThreadPoolExecutor(max_workers=5) as pool:
        list(pool.map(lambda t: deploy("B", t, [READER]), targets))
    assert all(index(t) == {"core:reader": READER, "core:paper": PAPER} for t in targets)


@pytest.mark.parametrize("corruption", [b"{", b"[]", b'{"modules": "wrong"}', b"\xff"])
def test_a_generated_index_is_rebuilt_on_deploy(lab, tmp_path, corruption):
    _, _, deploy = lab
    target = tmp_path / "target"
    deploy("A", target)
    index_file = target / ".duet/modules.json"
    before = index_file.read_bytes()
    index_file.chmod(0o644)
    index_file.write_bytes(corruption)
    deploy("A", target)
    assert index_file.read_bytes() == before


def test_binary_module_text_fails_before_write(lab, tmp_path):
    src, _, deploy = lab
    (src / "instructions/core/modules/paper/SKILL.md").write_bytes(b"\xff")
    target = tmp_path / "target"
    with pytest.raises(AgentDeployError, match="UTF-8"):
        deploy("A", target)
    assert not target.exists()


@pytest.mark.parametrize("where", ["references/link.md", "scripts/linked", "SKILL.md"])
def test_a_symlink_in_a_module_is_refused_before_write(lab, tmp_path, where):
    src, _, deploy = lab
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.md").write_text("secret")
    module = src / "instructions/core/modules/reader" if where != "SKILL.md" else src / "instructions/core/modules/paper"
    link = module / where
    if where == "SKILL.md":
        link.unlink()
    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        link.symlink_to(outside / "secret.md" if where.endswith(".md") else outside,
                        target_is_directory=not where.endswith(".md"))
    except OSError as exc:
        pytest.skip(f"cannot create a symlink: {exc}")
    target = tmp_path / "target"
    with pytest.raises(AgentDeployError, match="symlink"):
        deploy("A", target)
    assert not target.exists()


def test_excluded_folders_are_not_checked(lab, tmp_path):
    src, _, deploy = lab
    cache = src / "instructions/core/modules/reader/scripts/__pycache__"
    cache.mkdir(parents=True)
    try:
        (cache / "python").symlink_to(tmp_path)
    except OSError as exc:
        pytest.skip(f"cannot create a symlink: {exc}")
    deploy("A", tmp_path / "target")


def test_the_index_refuses_a_link(lab, tmp_path):
    _, _, deploy = lab
    target = tmp_path / "target"
    marker = tmp_path / "safe"
    marker.write_text("original")
    address = target / ".duet/modules.json"
    address.parent.mkdir(parents=True)
    try:
        address.symlink_to(marker)
    except OSError as exc:
        pytest.skip(f"cannot create a symlink: {exc}")
    with pytest.raises(AgentInstallError, match="symlink"):
        deploy("A", target)
    assert marker.read_text(encoding="utf-8") == "original"
    assert not (target / ".codex/duet-instructions.md").exists()
