"""The same ticket files and expectations drive the offline extension tests."""

import json
from datetime import date
from pathlib import Path

import pytest

from services.resolve_paths import WorkspaceRef
from services.tickets import run
from services.tickets.model import load_owner, find_ticket
from services.tickets.workspaces import effective_workspaces
from tests.test_ticket_cases import write_workspace

CASES = json.loads((Path(__file__).parents[3] / "tests/shared/ticket-workspaces.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["case"])
def test_workspace_inheritance(tmp_path, case):
    refs = [WorkspaceRef("O", write_workspace(tmp_path / "O", "O", "ABC"))]
    for name in ["A", "B"]:
        refs.append(WorkspaceRef(name, write_workspace(tmp_path / name, name, "inherit"), "O"))
    for folder, fields in {
        "work/ABC001": case["child"],
        "work/ABCX01": 'additional-workspaces: ["@A", "@B"]',
        "archive/a/b/c/ABCX02": 'additional-workspaces: ["@B", "@A"]',
        "backlog/a/ABCX03": "parent: ABC001",
        "work/ABCX04": "additional-workspaces: []",
        "archive/ABCX04": "additional-workspaces: []",
        "work/ABCX05": None,
        "work/ABCX06": "parent: ABCX01\nadditional-workspaces: null",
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
    assert record["additional_workspaces"] == case.get("own")
    assert ("**Additional workspaces:**" in lookup.text) == (case["effective"] != [])
    if "error" in case:
        assert case["error"] in lookup.text
