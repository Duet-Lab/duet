"""The same ticket files and expectations drive the offline extension tests."""

import json
from datetime import date
from pathlib import Path

import pytest

from duet.core.services.resolve_paths import WorkspaceRef
from duet.core.services.tickets import run
from duet.core.services.tickets.model import load_owner, find_ticket
from duet.core.services.tickets.workspaces import effective_workspaces
from tests.test_ticket_cases import write_workspace

CASES = json.loads((Path(__file__).parents[3] / "tests/shared/ticket-workspaces.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["case"])
def test_workspace_inheritance(tmp_path, case):
    refs = [WorkspaceRef("O", write_workspace(tmp_path / "O", "O", "ABC"))]
    for name in ["A", "B"]:
        refs.append(WorkspaceRef(name, write_workspace(tmp_path / name, name, "inherit"), "O"))
    for folder, fields in {
        "work/ABC001": case["child"],
        "work/ABCX01": 'additional-projects: ["@A", "@B"]',
        "archive/a/b/c/ABCX02": 'additional-projects: ["@B", "@A"]',
        "backlog/a/ABCX03": "parent: ABC001",
        "work/ABCX04": "additional-projects: []",
        "archive/ABCX04": "additional-projects: []",
        "work/ABCX05": None,
        "work/ABCX06": "parent: ABCX01\nadditional-projects: null",
    }.items():
        path = refs[0].folder / folder
        path.mkdir(parents=True)
        if fields is not None:
            (path / "INDEX.md").write_bytes(f"\ufeff---  \n{fields}\n--- \n".replace("\n", "\r\n").encode())
    owner = load_owner(refs[0], "ABC")
    result = effective_workspaces(find_ticket(owner, "ABC001"), owner)
    assert result.addresses == case["effective"]
    assert result.source == case["source"]
    lookup = run("tickets", refs, date.today(), number="ABC001")
    record = lookup.tickets[0]
    assert record["additional_projects"] == case.get("own")
    assert ("**Additional projects:**" in lookup.text) == (case["effective"] != [])
    if "error" in case:
        assert case["error"] in lookup.text
