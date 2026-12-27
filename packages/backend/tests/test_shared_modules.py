"""The same BB installation can serve many agents without sharing their catalogs."""

import json
import re
from concurrent.futures import ThreadPoolExecutor

import pytest

from services.agent_build import build_agent_bundle, find_agent
from services.agent_templates import AgentDeployError, AgentInstallError
from services.deploy_instructions import deploy_agent_environment


def put(file, data):
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(data, encoding="utf-8")


def module(target, name):
    index = json.loads((target / ".duet/modules.json").read_text(encoding="utf-8"))
    return index["modules"][name]


@pytest.fixture
def lab(tmp_path):
    src = tmp_path / "project"
    folders = {"Team": str(src)}
    root = tmp_path / "data/modules"
    core = src / "instructions/core"
    put(core / "agents/A.md", '---\nname: A\nmodules: ["@Team/instructions/core/modules/reader"]\n'
        '---\n# A\n\n{{{duet.catalog}}}\n')
    put(core / "agents/B.md", "---\nname: B\n---\n# B\n")
    put(core / "modules/reader/main.md",
        '---\nread_when: reading\nrequires: ["@Team/instructions/core/modules/paper"]\n'
        'commands: [{call: "!read", summary: "Read."}]\n---\nUse {{{duet.module_dir}}}.\n')
    put(core / "modules/reader/scripts/start.py", "print(10)\n")
    put(core / "modules/paper/SKILL.md", "---\nname: paper\ndescription: Read the paper.\n---\nA paper.\n")
    put(src / "instructions/other/modules/reader/main.md", "---\nread_when: charts\n---\nCharts.\n")

    def deploy(name, target, modules=()):
        spec = find_agent(name, folders)
        return deploy_agent_environment(spec, target, None, folders, shared_root=root,
                                        workspace_modules=list(modules))

    return src, folders, root, deploy


READER = "@Team/instructions/core/modules/reader"
OTHER = "@Team/instructions/other/modules/reader"


def test_shared_install_and_scoped_catalog(lab, tmp_path):
    src, _, root, deploy = lab
    one, two = tmp_path / "first", tmp_path / "second"
    deploy("A", one, [READER])
    key = module(one, "reader")
    assert re.fullmatch("[0-9a-f]{64}", key)
    assert module(one, "paper") == key
    installed = root / key / "reader"
    path = installed / "SKILL.md"
    assert installed.as_posix() in path.read_text(encoding="utf-8")
    assert not (one / ".duet/modules").exists()
    assert (installed / "scripts/start.py").read_text() == "print(10)\n"
    timestamps = [p.stat().st_mtime_ns for p in (path, one / ".duet/modules.json")]
    deploy("A", one, [READER])
    deploy("B", two, [READER])
    assert module(two, "reader") == key
    assert timestamps == [p.stat().st_mtime_ns for p in (path, one / ".duet/modules.json")]
    for env, name in ((one, "A"), (two, "B")):
        for f in (env / ".codex/duet-instructions.md", env / f".claude/agents/{name}.md",
                  env / f".agents/agents/{name}/agent.md"):
            prompt = f.read_text(encoding="utf-8")
            assert prompt.count("!read") == 1
            assert "load_module" in prompt and "bb duet load-module" in prompt
            assert "Read the paper." in prompt
            assert ".duet/modules/" not in prompt
    # The first agent sees an updated resource published through the second.
    put(src / "instructions/core/modules/reader/scripts/start.py", "print(11)\n")
    deploy("B", two, [READER])
    assert (installed / "scripts/start.py").read_text() == "print(11)\n"
    deploy("B", two)
    assert json.loads((two / ".duet/modules.json").read_text())["modules"] == {}
    assert "!read" not in (two / ".codex/duet-instructions.md").read_text(encoding="utf-8")
    assert path.exists() and module(one, "reader") == key


def test_names_are_local_and_ambiguous_catalogs_fail_before_writes(lab, tmp_path):
    _, _, root, deploy = lab
    one, two = tmp_path / "a", tmp_path / "b"
    deploy("A", one)
    deploy("B", two, [OTHER])
    assert module(one, "reader") != module(two, "reader")
    old = (one / ".duet/modules.json").read_bytes()
    with pytest.raises(AgentDeployError, match="conflicts"):
        deploy("A", one, [OTHER])
    assert (one / ".duet/modules.json").read_bytes() == old
    assert len(list(root.glob("*/reader/SKILL.md"))) == 2


def test_concurrent_deploys_do_not_prune_other_modules(lab, tmp_path):
    _, _, root, deploy = lab
    targets = [tmp_path / f"env{i}" for i in range(10)]
    with ThreadPoolExecutor(max_workers=5) as pool:
        list(pool.map(lambda t: deploy("B", t, [READER]), targets))
    assert len({module(t, "reader") for t in targets}) == 1
    assert len(list(root.glob("*/reader/SKILL.md"))) == 1


def test_shared_version_does_not_depend_on_last_publisher(lab, tmp_path):
    src, _, root, deploy = lab
    one, two = tmp_path / "first", tmp_path / "second"
    put(src / "instructions/viewer/agents/View.md", "---\nname: View\n---\n# View\n")
    for bundle, day in (("core", "01"), ("viewer", "02")):
        put(src / f"instructions/{bundle}/changeset/2026/03/{day}/1200_Reading.md",
            "---\ntimezone: America/Vancouver\naffects: [modules/reader]\n---\n")
    deploy("A", one)
    installed = root / module(one, "reader") / "reader/SKILL.md"
    before = installed.read_bytes()
    assert b"2026/03/01/1200_Reading" in before
    deploy("View", two, [READER])
    assert installed.read_bytes() == before


@pytest.mark.parametrize("corruption", [b"{", b"[]", b'{"modules": "wrong"}', b"\xff"])
def test_a_generated_index_is_rebuilt_on_deploy(lab, tmp_path, corruption):
    _, _, _, deploy = lab
    target = tmp_path / "target"
    deploy("A", target)
    index = target / ".duet/modules.json"
    before = index.read_bytes()
    index.chmod(0o644)
    index.write_bytes(corruption)
    deploy("A", target)
    assert index.read_bytes() == before


def test_duplicate_command_across_agent_and_project(lab, tmp_path):
    src, _, root, deploy = lab
    put(src / "instructions/other/modules/extra/main.md",
        '---\nread_when: always\ncommands: [{call: "!extra, !READ", summary: "Extra."}]\n---\nExtra.\n')
    with pytest.raises(AgentDeployError, match="duplicate command"):
        deploy("A", tmp_path / "target", ["@Team/instructions/other/modules/extra"])
    assert not root.exists()


def test_binary_module_text_fails_in_staging(lab, tmp_path):
    src, _, root, deploy = lab
    (src / "instructions/core/modules/paper/SKILL.md").write_bytes(b"\xff")
    with pytest.raises(AgentDeployError, match="UTF-8"):
        deploy("A", tmp_path / "target")
    assert not root.exists()


@pytest.mark.parametrize("link", ["root", "module", "index"])
def test_shared_store_and_index_refuse_links(lab, tmp_path, link):
    _, folders, root, deploy = lab
    target = tmp_path / "target"
    outside = tmp_path / "other"
    outside.mkdir()
    marker = outside / "safe"
    marker.write_text("original")
    key = build_agent_bundle(find_agent("A", folders), None, folders, tmp_path / "stage",
                             shared_root=root).module_keys["reader"]
    address = {"root": root, "module": root / key / "reader", "index": target / ".duet/modules.json"}[link]
    address.parent.mkdir(parents=True, exist_ok=True)
    try:
        address.symlink_to(marker if link == "index" else outside, target_is_directory=link != "index")
    except OSError as exc:
        pytest.skip(f"cannot create a symlink: {exc}")
    with pytest.raises(AgentInstallError, match="symlink"):
        deploy("A", target)
    assert marker.read_text() == "original"
    assert list(outside.iterdir()) == [marker]
    assert not (target / ".codex/duet-instructions.md").exists()
