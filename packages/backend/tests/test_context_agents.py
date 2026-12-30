"""The order of agents on the new-thread form (`services.focus.context_agents`)."""

from pathlib import Path
from types import SimpleNamespace

from duet.core.services.focus import Context, Node, context_agents as offered


def context_agents(ctx: Context) -> list[str]:
    return [name for name, _ in offered(ctx)]
from duet.core.services.manifest import Manifest


def node(name: str, parent: Node | None = None, *, meta: bool = False, agents: dict | None = None) -> Node:
    item = Node(name, Path("/p") / name, "Business", Manifest(4, name, meta=meta, agents=agents), parent)
    if parent:
        parent.children.append(item)
    return item


def context(roots: list[Node], owner: Node, additional: tuple[Node, ...] = ()) -> Context:
    ctx = Context(SimpleNamespace(folder=owner.folder), SimpleNamespace(), SimpleNamespace())
    ctx.roots = roots
    ctx.additional = list(additional)
    return ctx


def tree(branch: str):
    """A ticket's context holds only its own chain of projects, never their siblings."""
    nexus = node("Nexus", meta=True, agents={
        "ChiefEngineer": "subtree", "Genesis": "subtree", "IntentManager": "subtree",
        "Элон": "subtree", "Архивариус": "project"})
    lab = node("CyberLab")
    if branch == "duet":
        duet = node("DuetLab", lab, agents={"Builder": "subtree"})
        desk = node("ShellDesk", duet, agents={"ShellHelper": "project"})
        return nexus, lab, duet, desk
    games = node("MinecraftLab", lab, agents={"Steve": "subtree", "Genesis": "subtree"})
    return nexus, lab, games


def test_nearest_project_first_and_meta_project_last() -> None:
    nexus, lab, duet, _ = tree("duet")
    duet.children.clear()  # the desk is not in this ticket's context
    assert context_agents(context([nexus, lab], duet)) == [
        "Builder", "ChiefEngineer", "Genesis", "IntentManager", "Элон"]


def test_project_entries_count_only_in_the_owner_and_additional_projects() -> None:
    nexus = tree("duet")[0]
    assert "Архивариус" in context_agents(context([nexus], nexus))
    nexus, lab, duet, desk = tree("duet")
    assert "Архивариус" not in context_agents(context([nexus, lab], duet, (desk,)))
    assert "ShellHelper" in context_agents(context([nexus, lab], duet, (desk,)))


def test_a_project_entry_of_an_ancestor_does_not_reach_down() -> None:
    nexus, lab, duet, desk = tree("duet")
    duet.manifest.agents = {"Builder": "project"}
    assert "Builder" not in context_agents(context([nexus, lab], desk))


def test_a_project_lifts_an_inherited_agent() -> None:
    nexus, lab, games = tree("games")
    assert context_agents(context([nexus, lab], games)) == [
        "Steve", "Genesis", "ChiefEngineer", "IntentManager", "Элон"]


def test_each_agent_belongs_to_the_nearest_project_that_declares_it() -> None:
    nexus, lab, games = tree("games")
    assert offered(context([nexus, lab], games)) == [
        ("Steve", "MinecraftLab"), ("Genesis", "MinecraftLab"),
        ("ChiefEngineer", "Nexus"), ("IntentManager", "Nexus"), ("Элон", "Nexus")]


def test_distance_from_the_tickets_own_projects_not_depth_from_the_root() -> None:
    # Owner DuetLab sits high; the additional desk is deep in another enterprise.
    nexus, lab, duet, _ = tree("duet")
    duet.children.clear()
    home = node("Home")
    family = node("Family", home, agents={"Grandpa": "subtree"})
    kids = node("Kids", family, agents={"Parent": "subtree"})
    games = node("Games", kids, agents={"Player": "subtree"})
    order = context_agents(context([nexus, lab, home], duet, (games,)))
    assert order == ["Player", "Builder", "Parent", "Grandpa", "ChiefEngineer", "Genesis", "IntentManager", "Элон"]


def test_a_project_entry_of_a_meta_owner_reaches_its_own_tickets_with_any_desk() -> None:
    nexus = tree("duet")[0]
    news = node("News", nexus, agents={"News": "subtree"})
    order = context_agents(context([nexus], nexus, (news,)))
    assert order[0] == "News" and "Архивариус" in order


def test_a_desk_of_the_owner_goes_before_it_and_can_lift_a_shared_agent() -> None:
    nexus, lab, duet, desk = tree("duet")
    duet.manifest.agents = {"BusinessAgent": "subtree", "Shared": "subtree"}
    desk.manifest.agents = {"Shared": "subtree", "DeskAgent": "subtree"}
    assert offered(context([nexus, lab], duet, (desk,)))[:3] == [
        ("Shared", "ShellDesk"), ("DeskAgent", "ShellDesk"), ("BusinessAgent", "DuetLab")]
