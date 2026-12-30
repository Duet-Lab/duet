"""The additional projects of a ticket: context beside its owner, inherited on read."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from duet.core.normalization import normalize_path
from duet.core.services.at_paths import AtPathError, parse_at_path
from duet.core.services.manifest import Manifest, read_manifest
from duet.core.services.resolve_paths import TICKET_NUMBER_RE, WorkspaceRef
from duet.core.services.tickets.frontmatter import ADDITIONAL_PROJECTS, FieldError
from duet.core.services.tickets.model import Ticket, TicketEnv, TicketError, TicketOwner


@dataclass(frozen=True)
class Issue:
    number: str
    field: str
    message: str


@dataclass(frozen=True)
class EffectiveWorkspaces:
    # None means unknown, not an invitation to use the owner's repositories.
    addresses: list[str] | None
    source: str | None = None
    issue: Issue | None = None


EffectiveProjects = EffectiveWorkspaces


def effective_workspaces(ticket: Ticket, owner: TicketOwner) -> EffectiveWorkspaces:
    """Follow parent links on the already loaded shelves, including the archive."""
    seen = set()
    while True:
        seen.add(ticket.number)
        field = ADDITIONAL_PROJECTS
        try:
            own = ticket.own_additional_projects()
            if own is not None:
                return EffectiveWorkspaces(own, ticket.number)
            field = "parent"
            parent = ticket.parent_number()
        except FieldError as error:
            return EffectiveWorkspaces(None, issue=Issue(ticket.number, field, str(error)))
        if not parent:
            return EffectiveWorkspaces([])
        matches = owner.find(parent)
        if parent in seen:
            reason = f"Parent cycle at {parent}."
        elif not TICKET_NUMBER_RE.fullmatch(parent) or not parent.startswith(owner.code):
            reason = "Invalid parent number for this owner."
        elif not matches:
            reason = f"Parent {parent} not found."
        elif len(matches) > 1:
            reason = f"Multiple folders for parent {parent}."
        else:
            ticket = matches[0]
            continue
        return EffectiveWorkspaces(None, issue=Issue(ticket.number, field, reason))


effective_projects = effective_workspaces


def workspace_name(address: str) -> str | None:
    try:
        head = parse_at_path(address).head
    except AtPathError:
        return None
    if normalize_path(address) != "@" + head or TICKET_NUMBER_RE.fullmatch(head):
        return None
    return head


project_name = workspace_name


class WorkspaceDirectory:
    """Live manifests shared by all address and ancestor checks in one request."""

    def __init__(self, env: TicketEnv):
        self.env = env
        self._manifests: dict[Path, tuple[Manifest | None, str]] = {}

    def inspect(self, ref: WorkspaceRef) -> tuple[Manifest | None, str]:
        if ref.folder not in self._manifests:
            errors = []
            try:
                manifest = read_manifest(ref.folder, errors)
            except (OSError, UnicodeError, ValueError):
                manifest = None
            problem = ""
            if not manifest:
                code = errors[-1]["reason_code"] if errors else ""
                problem = {
                    "missing_workspace_name": "Missing INDEX.md or project name.",
                    "invalid_workspace_index": "Invalid project INDEX.md.",
                    "unrecognized_manifest_version": "Unsupported context.json version.",
                }.get(code, "Missing, unreadable, or invalid context.json.")
            elif normalize_path(manifest.name) != normalize_path(ref.name):
                manifest, problem = None, "Project name does not match the registry."
            self._manifests[ref.folder] = manifest, problem
        return self._manifests[ref.folder]

    def resolve(self, address: str) -> tuple[WorkspaceRef | None, str]:
        name = workspace_name(address)
        if not name:
            return None, "Invalid project address:"
        if self.env.repos and (self.env.repos / name).is_dir():
            return None, "A repository is not a project:"
        matches = [w for w in self.env.workspaces if normalize_path(w.name) == name]
        if not matches:
            return None, "No registered project named"
        if len(matches) > 1:
            return None, "Ambiguous project address:"
        ref = matches[0]
        manifest, problem = self.inspect(ref)
        if not manifest:
            return ref, problem
        return ref, ""

    def check(self, addresses: list[str]) -> Iterator[tuple[WorkspaceRef | None, str]]:
        """Keep one result per position, including invalid entries and duplicates."""
        seen: set[str] = set()
        for address in addresses:
            key = normalize_path(address)
            if key in seen:
                yield None, "Duplicate project address:"
            else:
                seen.add(key)
                yield self.resolve(address)


ProjectDirectory = WorkspaceDirectory


def checked_workspaces(env: TicketEnv, owner: TicketOwner, value: list[str] | str) -> list[str] | None:
    if value == "":
        return None
    if not isinstance(value, list):
        raise TicketError('Pass an array of project addresses or "" to remove the field.')
    addresses = [normalize_path(address) for address in value]
    for address, (ref, problem) in zip(addresses, WorkspaceDirectory(env).check(addresses)):
        if problem:
            raise TicketError(f"{problem.rstrip('.')} `{address}`. Nothing was changed.")
        if ref.folder == owner.folder:
            raise TicketError(f"`{address}` owns the ticket and is always part of its context. "
                              f"List only additional projects. Nothing was changed.")
    return addresses


checked_projects = checked_workspaces
