"""Build a focus ticket's context from one registry snapshot, then render it."""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from duet.core.scanner import _same_address
from duet.core.services.manifest import Manifest
from duet.core.services.resolve_paths import DATA_HEAD, USER_HEAD, WorkspaceRef, user_data_path
from duet.core.services.tickets.context_text import additional_lines, address_issue, code, issue_line, plain, ticks
from duet.core.services.tickets.model import Ticket, TicketOwner
from duet.core.services.tickets.views import STATE_LABELS
from duet.core.services.tickets.workspaces import EffectiveWorkspaces, WorkspaceDirectory, effective_workspaces


@dataclass
class Node:
    name: str
    folder: Path
    role: str
    manifest: Manifest | None = None
    parent: Node | None = None
    children: list[Node] = field(default_factory=list)


@dataclass
class Repository:
    address: str
    products: list[str] = field(default_factory=list)
    references: list[str] = field(default_factory=list)
    conflict: bool = False


@dataclass
class Context:
    owner: TicketOwner
    ticket: Ticket
    workspaces: EffectiveWorkspaces
    roots: list[Node] = field(default_factory=list)
    additional: list[Node] = field(default_factory=list)
    repositories: dict[str, Repository] = field(default_factory=dict)
    product_order: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def add_repositories(self, node: Node) -> None:
        product = node
        while product and not product.manifest.git_repos:
            product = product.parent
        for source, products in [(product, True), (node, False)]:
            if not source:
                continue
            manifest = source.manifest
            entries = manifest.git_repos if products else manifest.reference_repos
            for alias, address in (entries or {}).items():
                repo = self.repositories.setdefault(alias, Repository(address))
                if not _same_address(repo.address, address):
                    repo.conflict = True
                if products and not repo.products:
                    self.product_order.append(alias)
                roles = repo.products if products else repo.references
                if source.name not in roles:
                    roles.append(source.name)


def build_context(owner: TicketOwner, ticket: Ticket, directory: WorkspaceDirectory,
                  refs: dict[int, WorkspaceRef], parents: dict[int, int | None],
                  meta_roots: list[int] | None = None) -> Context:
    context = Context(owner, ticket, effective_workspaces(ticket, owner))
    by_folder = {ref.folder: key for key, ref in refs.items()}
    visited: dict[int, Node | None] = {}

    def include(key: int | None) -> Node | None:
        """Return the project node. Broken links split the tree."""
        if key is None:
            return None
        if key in visited:
            return visited[key]
        visited[key] = None
        if key not in refs:
            context.errors.append("* A project ancestor is missing from the registry.")
            return None
        ref = refs[key]
        parent = include(parents[key])
        manifest, problem = directory.inspect(ref)
        if not manifest:
            context.errors.append(f"* {code('@' + ref.name)}: {problem} The ancestry is incomplete.")
            return None
        role = ("Meta Project" if (parents[key] is None and manifest.meta) else
                "Enterprise" if parents[key] is None else
                "Business Desk" if manifest.inherits_tickets else "Business")
        node = Node(ref.name, ref.folder, role, manifest, parent)
        (parent.children if parent else context.roots).append(node)
        visited[key] = node
        return node

    for meta_key in meta_roots or ():
        include(meta_key)
    home = include(by_folder[owner.folder])
    result = context.workspaces
    if result.issue:
        context.errors.append(issue_line(result.issue))
    if result.addresses == [] and home:
        context.add_repositories(home)
    addresses = result.addresses or []
    for address, (ref, problem) in zip(addresses, directory.check(addresses)):
        if problem:
            context.errors.append(issue_line(address_issue(result.source, address, problem)))
            if ref:
                # A registered but unreadable source still has known ancestors.
                include(parents[by_folder[ref.folder]])
        else:
            node = include(by_folder[ref.folder])
            if node:
                context.additional.append(node)
                context.add_repositories(node)

    focus = Node(ticket.number, ticket.folder, "Focus Ticket")
    (home.children if home else context.roots).append(focus)
    for alias, repo in context.repositories.items():
        if repo.conflict:
            sources = ", ".join(code("@" + name) for name in dict.fromkeys(repo.products + repo.references))
            context.errors.append(f"* Conflicting addresses for {code(alias)} in {sources}.")
    return context


def _tree(roots: list[Node]) -> tuple[str, list[Node]]:
    rows: list[tuple[str, str]] = []
    ordered = []

    def walk(node: Node, prefix: str = "", connector: str = "") -> None:
        rows.append((prefix + connector + plain(node.name), node.role))
        if node.manifest:
            ordered.append(node)
        indent = "" if not connector else ("│   " if connector == "├── " else "    ")
        for i, child in enumerate(node.children):
            walk(child, prefix + indent, "└── " if i == len(node.children) - 1 else "├── ")

    for root in roots:
        if rows:
            rows.append(("", ""))
        walk(root)
    width = max(len(name) for name, _ in rows) + 2
    text = "\n".join(f"{name:<{width}}← {role}" if role else "" for name, role in rows)
    fence = ticks(text, 3)
    return f"{fence}text\n{text}\n{fence}", ordered


def context_agents(context: Context) -> list[tuple[str, str]]:
    """The agents the new-thread form offers in this ticket, in display order, each with the project that offers it.

    The ticket's own projects (its owner and additional projects) speak first,
    then their parents, then grandparents, and a meta project last. At the
    same distance the more deeply nested project goes first (a desk before the
    business it belongs to), then the order of the context. Within a manifest the
    order is the order of its `agents`. A `project` entry counts only in the
    ticket's own projects; a `subtree` entry counts in every ticket whose
    context holds its project. An agent several projects declare belongs to
    the nearest of them.
    """
    _, nodes = _tree(context.roots) if context.roots else ("", [])
    own = [node for node in nodes if node.folder == context.owner.folder] + list(context.additional)
    distance: dict[int, int] = {}
    for node in own:
        step = 0
        while node:
            distance[id(node)] = min(distance.get(id(node), step), step)
            node, step = node.parent, step + 1
    far = len(nodes) + 1

    def depth(node: Node) -> int:
        level = 0
        while node.parent:
            node, level = node.parent, level + 1
        return level

    ranked = sorted(enumerate(nodes), key=lambda item: (
        item[1].manifest.meta, distance.get(id(item[1]), far), -depth(item[1]), item[0]))
    offered: dict[str, str] = {}
    for _, node in ranked:
        for name, scope in (node.manifest.agents or {}).items():
            if scope == "subtree" or distance.get(id(node)) == 0:
                offered.setdefault(name, node.name)
    return list(offered.items())


def _repositories(context: Context, products: bool) -> list[str]:
    """The repos to name, product or reference ones. A repo with conflicting addresses is named nowhere."""
    return [alias for alias in (context.product_order if products else context.repositories)
            if not context.repositories[alias].conflict
            and bool(context.repositories[alias].products) == products]


def focus_folders(context: Context, data: Path) -> list[dict]:
    """The folders of a focus ticket for a shell to show: what `render_context` names for agents.

    Each is `{address, path, kind, exists}`; `kind` is `ticket`, `worktree`,
    `project`, `product`, `reference`, `duet-data`, or `user-data`. The last two
    belong to the machine, not the ticket: `@DuetData` and the person's home
    folder `@UserData`, the places a person reaches for beside the ticket's own.
    """
    ticket = context.ticket
    repos = data / "repos"
    rows = [("ticket", ticket.number, ticket.folder)]
    rows += [("worktree", f"{alias}.wt-{ticket.number}", repos / f"{alias}.wt-{ticket.number}")
             for alias in ticket.branches.repos]
    rows += [("project", node.name, node.folder) for node in _tree(context.roots)[1]]
    for products, kind in [(True, "product"), (False, "reference")]:
        rows += [(kind, f"{alias}.git", repos / f"{alias}.git") for alias in _repositories(context, products)]
    rows.append(("duet-data", DATA_HEAD, data))
    home = user_data_path()
    if home is not None:
        rows.append(("user-data", USER_HEAD, home))
    return [{"address": f"@{name}", "path": str(folder), "kind": kind, "exists": Path(folder).is_dir()}
            for kind, name, folder in rows]


def render_context(context: Context, data: Path) -> str:
    ticket, owner = context.ticket, context.owner
    tree, nodes = _tree(context.roots)
    lines = ["**Context:**", "", tree, "", "**Paths:**", "", f"* `@DuetData`: {code(str(data))}"]
    for item in [*nodes, ticket]:
        name = ticket.number if item is ticket else item.name
        lines.append(f"* {code('@' + name)}: {code(str(item.folder))}")

    for products, title in [(True, "Product"), (False, "Reference")]:
        rows = []
        for alias in _repositories(context, products):
            repo = context.repositories[alias]
            clone = alias + ".git"
            row = f"* {code('@' + clone)}: {code(str(data / 'repos' / clone))}"
            if products and repo.references:
                row += " (reference in " + ", ".join(code("@" + n) for n in repo.references) + ")"
            rows.append(row)
        if rows:
            lines += ["", f"**{title} repositories:**", "", *rows]

    title = f" {plain(ticket.name)}" if ticket.name else ""
    lines += ["", f"**Ticket code:** {code(owner.code)}, owned by {code('@' + owner.name)}.",
              f"**Focus ticket:** {code('@' + ticket.number)}{title} — "
              f"{ticket.ticket_type}, {STATE_LABELS[ticket.shelf]}.",
              *additional_lines(context.workspaces, ticket.number)]
    branch = ticket.branches
    if branch.branch:
        lines.append(f"**Branch:** {code(branch.branch)}")
    for alias in branch.repos:
        path = data / "repos" / f"{alias}.wt-{ticket.number}"
        lines.append(f"* {code(alias)}: {code(str(path))}" + ("" if path.is_dir() else " (missing)"))
    for alias, name in branch.parked.items():
        lines.append(f"* Parked in {code(alias)}: {code(name)}")
    if context.errors:
        lines += ["", "**Errors:**", "", *context.errors]
    steps = []
    if nodes:
        steps += ["1. Read the project entry points in order:",
                  *(f"   - {code(str(node.folder / 'INDEX.md'))}" for node in nodes)]
    if ticket.has_index and not ticket.read_error:
        steps += [f"{2 if nodes else 1}. Read the focus ticket entry point:",
                  f"   - {code(str(ticket.index_path))}"]
    if steps:
        lines += ["", "**Next immediate steps:**", "", *steps]
    return "\n".join(lines)


def _deploy_key(ref: str) -> str:
    """The name an alpha path installs under, compared as the file systems of all three OSes do."""
    tail = ref.rstrip("/").rsplit("/", 1)[-1]
    return unicodedata.normalize("NFC", tail).casefold()


def _walk_projects(context: Context, visit) -> None:
    """Call `visit(node, inherited)` down `context`'s project tree, meta roots first.

    `visit` returns what the node's children inherit. Every other root starts
    from what the meta roots leave, so the meta project is an ancestor of all.
    """
    def walk(node: Node, inherited):
        local = visit(node, inherited)
        for child in node.children:
            if child.manifest is not None:
                walk(child, local)
        return local

    meta_inherited: dict[str, int] = {}
    for root in context.roots:
        if root.manifest and root.manifest.meta:
            meta_inherited = walk(root, meta_inherited)
    for root in context.roots:
        if root.manifest and not root.manifest.meta:
            walk(root, meta_inherited)


def _inherited_refs(context: Context, key: str) -> list[str]:
    """The effective alpha paths of the manifest list `key` across `context`'s project tree.

    A descendant project overrides an ancestor's entry of the same deploy name;
    sibling branches (additional projects included) keep their own entries, so
    a genuine collision surfaces where they are installed.
    """
    raw: list[str] = []
    overridden: set[int] = set()

    def visit(node: Node, inherited: dict[str, int]) -> dict[str, int]:
        local = dict(inherited)
        for ref in getattr(node.manifest, key) or []:
            name = _deploy_key(ref)
            if name in local:
                overridden.add(local[name])
            local[name] = len(raw)
            raw.append(ref)
        return local

    _walk_projects(context, visit)
    return list(dict.fromkeys(ref for slot, ref in enumerate(raw) if slot not in overridden))


def context_workspace_declarations(context: Context) -> tuple[list[str], dict]:
    """Collect effective standalone `skills` and `mcp_servers` across `context`'s project tree.

    A descendant project overrides an ancestor project's skill of the same
    deploy name; sibling branches keep their own entries so genuine collisions
    surface during staging.
    """
    merged_mcp: dict = {}

    def visit(node: Node, inherited: dict) -> dict:
        if node.manifest.mcp_servers:
            merged_mcp.update(node.manifest.mcp_servers)
        return inherited

    _walk_projects(context, visit)
    return _inherited_refs(context, "skills"), merged_mcp


def context_workspace_modules(context: Context) -> list[str]:
    """Keep every source. Only the compiler can detect conflicting bundle or command names."""
    refs: dict[str, None] = {}

    def collect(node: Node, inherited: dict) -> dict:
        for ref in node.manifest.modules or []:
            refs[ref] = None
        return inherited

    _walk_projects(context, collect)
    return list(refs)
