"""Focus tabs for a shell: the bar, where each tab is, and what it returns to."""

from __future__ import annotations

import logging
import re
from dataclasses import replace
from pathlib import Path

from duet.core.config import ConfigError
from duet.core.services import navigator
from duet.core.services.agent_templates import AgentDeployError
from duet.core.services.resolve_paths import list_ticket_folders
from duet import locks
from duet.core.services.tabs.locks import DeployBusy, deploy_lock
from duet.core.services.tabs.pages import PageError, PageWriter, check_open_page, check_page, check_search
from duet.core.services.tabs.store import ACTIVE, BASKET, PINNED, UNSET, Layout, Tab, TabError, is_new_intent
from duet.core.services.tabs.tickets import TicketFacts, read_tickets
from duet.core.services.tickets.model import TicketError, TicketLookupError, owner_for_code, owners_with_codes, parse_number
from duet.core.services.tickets.naming import humanize_name

logger = logging.getLogger(__name__)

_SECTION_RE = re.compile(r"sec_[A-Za-z0-9]+")


class TabsService:
    """Tabs, backed by the files in `TabStore` and the tickets they stand for."""

    def __init__(self, orientation):
        self._orientation = orientation
        self._pages = PageWriter(self._locate, self._canonical)

    @property
    def store(self):
        return self._orientation.tab_store

    def tabs(self) -> dict:
        """Every tab: pinned, then active, each in its order on the bar, then the Basket, newest first."""
        layout, tabs = self.store.read()
        facts = self._read([tab.number for tab in tabs])
        shared = _shared_sections(tabs)
        by_number = {tab.number: self._describe(tab, layout, facts[tab.number], shared) for tab in tabs}
        by_number.update({number: _describe_new(number, layout) for number in layout.active if is_new_intent(number)})
        basket = sorted((tab for tab in tabs if layout.place(tab.number) == BASKET),
                        key=lambda tab: tab.paused.timestamp() if tab.paused else 0, reverse=True)
        order = [*layout.pinned, *layout.active, *(tab.number for tab in basket)]
        return {"tabs": [by_number[number] for number in order], "errors": list(layout.errors)}

    def new_intent(self) -> dict:
        """Add a New intent tab: a tab without a ticket, for choosing one."""
        number = self.store.add_new_intent()
        return {"tab": _describe_new(number, self.store.layout())}

    def create(self, ticket: object, section_id: object, instead: object = None) -> dict:
        """Create the tab of a ticket, or return the one it already has with `created: false`.

        `instead` is the New intent tab where the ticket was chosen: the new tab takes its place.
        """
        number, instead = _number(ticket), _new_intent(instead)
        if not isinstance(section_id, str) or not _SECTION_RE.fullmatch(section_id):
            raise TabError("`sectionId` must be a BB section ID")
        facts = self._read([number], live=True)[number]
        if not facts.folder:
            raise TabError(facts.errors[0])
        return {"created": self.store.create(number, section_id, instead), "tab": self.tab(number, facts)}

    def place(self, tab: object, to: object, before: object = UNSET) -> dict:
        """Move a tab on the bar or pause it. Reads no tickets, so a stalled drive can't delay it."""
        if to not in (PINNED, ACTIVE, BASKET):
            raise TabError("`to` must be `active`, `pinned`, or `basket`")
        neighbor = before if before is UNSET or before is None else _on_the_bar(before)
        layout = self.store.place(_on_the_bar(tab), to, neighbor)
        return {"pinned": list(layout.pinned), "active": list(layout.active)}

    def save_page(self, ticket: object, page: object, *, wait: bool = False) -> dict:
        """Remember the last page of a tab. The server queues it; a one-shot caller waits."""
        number = _number(ticket)
        if not self.store.exists(number):
            raise TabError(f"{number} has no tab")
        try:
            checked = check_page(page)
            if wait:
                self._pages.write_front(number, checked)
            else:
                self._pages.save(number, checked)
        except PageError as error:
            raise TabError(str(error)) from error
        return {"ok": True}

    def open_page(self, ticket: object, page: object) -> dict:
        """Keep a page open in the tab's sidebar. Returns the open pages once they are on disk."""
        return self._set_open(ticket, page, True)

    def close_page(self, ticket: object, page: object) -> dict:
        """Close a page of the tab's sidebar. The page need not exist any more. A search is closed by its ID."""
        return self._set_open(ticket, page, False)

    def update_page(self, ticket: object, page: object) -> dict:
        """Change an open search in its place. One that isn't open stays closed. Returns the open pages."""
        number = self._with_tab(ticket)
        try:
            return {"open": list(self._pages.update_search(number, self._canonical(check_search(page))))}
        except PageError as error:
            raise TabError(str(error)) from error

    def save_search_results(self, ticket: object, search: object, text: object) -> dict:
        """Keep the results of an open search in the ticket's folder. Returns `{address}` once they are on disk."""
        number = self._with_tab(ticket)
        if not isinstance(search, str) or not isinstance(text, str):
            raise TabError("`search` must be a search ID and `text` the report")
        try:
            return {"address": self._pages.write_report(number, search, text)}
        except PageError as error:
            raise TabError(str(error)) from error

    def _set_open(self, ticket: object, page: object, opened: bool) -> dict:
        number = self._with_tab(ticket)
        try:
            if not opened and isinstance(page, dict) and set(page) == {"search"}:
                # Closing a search deletes its report, unless the report itself is pinned.
                closed, deleted, problem = self._pages.close_search(number, check_page(page)["search"])
                return {"open": list(closed), "deleted": deleted, **({"deleteError": problem} if problem else {})}
            asked = check_open_page(page)
            return {"open": list(self._pages.set_open(number, self._canonical(asked), opened, asked))}
        except PageError as error:
            raise TabError(str(error)) from error

    def _with_tab(self, ticket: object) -> str:
        number = _number(ticket)
        if not self.store.exists(number):
            raise TabError(f"{number} has no tab")
        return number

    def open_ticket(self, existing: object = None, workspace: object = None, new: object = None,
                    home: object = False, instead: object = None, project: object = None) -> dict:
        """Find or create a ticket for the navigator and bring its tab back if it has one.

        Exactly one of: `existing`, a ticket number; `project` (or `workspace`) with `new`, the
        name of a ticket to create; `project` (or `workspace`) with `home`, for its Curator. A
        ticket without a tab is returned with `tab: null`: the shell makes the
        BB section first and then calls `create`.

        `instead` is the New intent tab where the ticket was chosen. The ticket's
        tab takes its place, or just replaces it when it is on the bar already.
        """
        instead = _new_intent(instead)
        if project is not None and workspace is not None:
            raise TabError("pass only one of `project` and `workspace`")
        chosen = project if project is not None else workspace
        texts = [value for value in (existing, chosen, new) if value is not None]
        ways = [existing is not None, new is not None, home is True]
        if (not all(isinstance(value, str) for value in texts) or ways.count(True) != 1
                or (chosen is None) != (existing is not None)):
            raise TabError("pass `existing`, or `project` with either `new` or `home: true`")
        env = self._orientation.ticket_env()
        if new is not None:
            return self._opened(navigator.create(env, chosen, new), instead, created=True)
        return self._opened(navigator.take(env, existing) if existing is not None
                            else navigator.open_home(env, chosen), instead)

    def _opened(self, ticket: dict, instead: str | None = None, created: bool = False) -> dict:
        """The answer for a ticket that has been found, taken into work, or created.

        From here on nothing may say that nothing was changed. A person who then
        asks again would get a second ticket, so a failure becomes one of `errors`
        of an answer that has the number.
        """
        number = ticket["number"]
        tab, errors = None, []
        try:
            # Without a tab the bar isn't read at all: a layout that can't be read would hide the number.
            known = self.store.exists(number)
            if known:
                errors = self.bring_back(number, instead)
            # After the deploys, which take a while: another window may have sent its last page meanwhile.
            facts = self._facts_again(ticket)
            if known:
                tab = self.tab(number, facts)
        except (TabError, OSError, ConfigError) as error:
            # A tab that can't be read is still there, so the shell must not make a section for a new one.
            # A ticket made a moment ago has none yet, and its number matters more than the reason.
            if not created:
                raise TabError(f"{number} is open in {ticket['shelf']}, but its tab isn't back: {error}") from error
            logger.warning("Created %s, but couldn't look at its tab: %s", number, error)
            errors, facts = [str(error)], self._facts_again(ticket)
        return {"ticket": {"number": number, "name": facts.name, "icon": facts.icon}, "tab": tab,
                "errors": errors if tab else [*errors, *facts.errors]}

    def _facts_again(self, ticket: dict) -> TicketFacts:
        """Details for the answer about a ticket that is already open. Never raises.

        The work is done, so nothing that goes wrong here may turn the answer into a
        refusal: not a stalled drive, and not settings that are being rewritten.
        """
        number = ticket["number"]
        try:
            return self._read([number], live=True)[number]
        except Exception:
            # The reason stays in the log: written for a refusal, it may say that nothing was changed.
            logger.exception("Opened %s, but couldn't read it again", number)
            return TicketFacts(number, humanize_name(ticket["name"]) or None, shelf=ticket["shelf"],
                               errors=("the ticket is open, but couldn't be read again; its icon, files, "
                                       "and last page are unknown for now",))

    def bring_back(self, number: str, instead: str | None = None) -> list[str]:
        """Put a tab from the Basket on the bar, with its agents' instructions up to date.

        Forks, side chats, and handoffs start in an agent's folder without asking
        Duet, so the folder must be current before the tab is there to use. An
        agent that doesn't build doesn't hold the tab back: its error is returned.
        Call it without `disk_lock`.
        """
        # A tab that is on the bar has nothing to wait for, whatever is being deployed into it.
        if self.store.layout().place(number) != BASKET:
            self.store.show(number, instead)
            return []
        try:
            with locks.deployment.hold(), deploy_lock(number):
                if self.store.layout().place(number) != BASKET:
                    self.store.show(number, instead)
                    return []
                errors = [error for agent in self.store.agents(number) if (error := self._deploy(agent, number))]
                self.store.show(number, instead)
                return errors
        except (DeployBusy, locks.Busy) as error:
            raise TabError(str(error)) from error

    def tab(self, number: str, facts: TicketFacts | None = None) -> dict | None:
        """One tab as `tabs` describes it, or None."""
        layout, tabs = self.store.read()
        tab = next((tab for tab in tabs if tab.number == number), None)
        if tab is None:
            return None
        facts = facts or self._read([number])[number]
        return self._describe(tab, layout, facts, _shared_sections(tabs))

    def _read(self, numbers: list[str], live: bool = False) -> dict[str, TicketFacts]:
        """Read tickets, with the front page from memory while it waits to be written.

        Only the front page comes from memory. What is open, and a file that can't
        be read, are always as the disk has them.

        `live` reads the ticket codes from disk, not from the last scan: what has
        just been opened may have a code the registry doesn't know yet. The poll
        of the bar doesn't do that, or it would depend on every cloud drive.
        """
        # Asked first: a page written while the tickets are read is on disk by then.
        waiting = {number: page for number in numbers if (page := self._pages.pending(number))}
        env = self._orientation.ticket_env()
        codes = owners_with_codes(env.workspaces) if live else self._orientation.ticket_codes()
        facts = read_tickets(env, codes, numbers)
        for number, (page, error) in waiting.items():
            late = (f"the last page isn't saved yet: {error}",) if error else ()
            facts[number] = replace(facts[number], page=page, errors=(*facts[number].errors, *late))
        return facts

    def _describe(self, tab: Tab, layout: Layout, facts: TicketFacts, shared: dict[str, list[str]]) -> dict:
        errors = [*([tab.error] if tab.error else []), *facts.errors]
        section = None if tab.error else tab.section_id
        if tab.section_id in shared:
            errors.insert(0, f"tabs {' and '.join(shared[tab.section_id])} name the same section, so neither opens")
            section = None
        place = layout.place(tab.number)
        return {
            "ticket": tab.number, "place": place, "sectionId": section, "name": facts.name, "icon": facts.icon,
            "color": tab.color, "shelf": facts.shelf,
            "paused": tab.paused.isoformat() if tab.paused and place == BASKET else None,
            "page": _front(facts.page, facts.open), "open": list(facts.open), "projects": list(facts.projects),
            "errors": errors,
        }

    def _canonical(self, page: dict) -> dict:
        """A page of a document or a folder under its one address, however the shell reached it.

        The same file must not be open twice, and the address must outlive a move of
        its ticket. An address that leads nowhere any more is kept as it is, so it can
        still be closed.
        """
        if "file" in page:
            return {**page, "file": self._one_address([page["file"]])[0]}
        if "in" in page:
            # A search looks in each place once, however it was reached.
            return {**page, "in": list(dict.fromkeys(self._one_address(page["in"])))}
        return page

    def _one_address(self, addresses: list[str]) -> list[str]:
        try:
            found = self._orientation.locate_paths(addresses)
        except Exception:  # A drive that doesn't answer must not lose the page.
            logger.exception("Couldn't find the one address of %s", ", ".join(addresses))
            return addresses
        return [item.get("canonical", address) for item, address in zip(found, addresses)]

    def _deploy(self, agent: str, number: str) -> str | None:
        try:
            report = self._orientation.deploy_instructions(agent, number)
        except AgentDeployError as error:
            return str(error)
        return None if report["status"] == "ok" else f"{agent} is not an agent Duet knows: {report['reason']}"

    def _locate(self, number: str) -> Path:
        """The ticket's folder right now. It takes no lock, so it may look in the middle of a move.

        The codes of the last scan are tried first: those on disk cost a look at every
        workspace. A code assigned since then is only on disk.
        """
        try:
            return _ticket_folder(self._orientation.ticket_codes(), number)
        except (TicketLookupError, FileNotFoundError):
            return _ticket_folder(owners_with_codes(self._orientation.ticket_env().workspaces), number)


def _front(page: dict | None, open_pages: tuple[dict, ...]) -> dict | None:
    """The page to return to. A search that is closed is none, even while its ID waits to be written."""
    if page and "search" in page and not any(row.get("search") == page["search"] for row in open_pages):
        return None
    return page


def _ticket_folder(codes: list, number: str) -> Path:
    owner = owner_for_code(codes, number[:3])
    found = [folder for folder, _, name in list_ticket_folders(Path(owner.folder), strict=True)
             if name[:6] == number]
    if len(found) != 1:
        raise FileNotFoundError(f"ticket {number} is on {'no shelf' if not found else 'several shelves'}")
    return found[0]


def _shared_sections(tabs: list[Tab]) -> dict[str, list[str]]:
    """Sections that more than one tab names. Which one is right is for a person to say."""
    owners: dict[str, list[str]] = {}
    for tab in tabs:
        if tab.section_id:
            owners.setdefault(tab.section_id, []).append(tab.number)
    return {section: numbers for section, numbers in owners.items() if len(numbers) > 1}


def _describe_new(number: str, layout: Layout) -> dict:
    """A New intent tab in the shape of the others. The shell gives it its constant name and icon."""
    return {
        "ticket": None, "new": number, "place": ACTIVE, "sectionId": None, "name": None, "icon": None,
        "color": layout.new_colors.get(number), "shelf": None, "paused": None, "page": None, "open": [],
        "projects": [], "errors": [],
    }


def _on_the_bar(raw: object) -> str:
    return raw if is_new_intent(raw) else _number(raw)


def _new_intent(raw: object) -> str | None:
    if raw is None or is_new_intent(raw):
        return raw
    raise TabError("`instead` must be a New intent tab, such as `new-1`")


def _number(raw: object) -> str:
    if not isinstance(raw, str):
        raise TabError("expected a ticket number")
    try:
        return parse_number(raw)
    except TicketError as error:
        raise TabError(str(error)) from error
