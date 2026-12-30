"""Local shell requests. No access to command-line parsing or HTTP."""

from duet.core.services import navigator
from duet.core.services.tabs.store import TabError

# The same required and optional request fields for both clients.
FIELDS = {
    "board": ((), ("project", "workspace")),
    "assign_code": ((), ("project", "workspace", "own", "inherit")),
    "open_ticket": ((), ("existing", "project", "workspace", "new", "home", "instead")),
    "list_tabs": ((), ()),
    "new_intent": ((), ()),
    "create": (("ticket", "sectionId"), ("instead",)),
    "place": (("tab", "to"), ("before",)),
    "save_page": (("ticket", "page"), ()),
    "open_page": (("ticket", "page"), ()),
    "close_page": (("ticket", "page"), ()),
    "update_page": (("ticket", "page"), ()),
    "search_results": (("ticket", "search", "text"), ()),
    "folders": (("ticket",), ()),
    "resolve": (("addresses",), ()),
}


def check_fields(operation: str, body: dict) -> None:
    required, optional = FIELDS[operation]
    for name in required:
        if name not in body:
            raise ValueError(f"missing {name!r}")
    for name in body:
        if name not in required and name not in optional:
            raise ValueError(f"unknown {name!r}")


def _text(value: object) -> str:
    if not isinstance(value, str):
        raise TabError("expected text")
    return value


class Shell:
    """Workspace operations shared by HTTP and the command line."""

    def __init__(self, orientation, entities, tabs):
        self.orientation = orientation
        self.entities = entities
        self.tabs = tabs

    def list_tabs(self) -> dict:
        return self.tabs.tabs()

    def new_intent(self) -> dict:
        return self.tabs.new_intent()

    def create(self, ticket, sectionId, instead=None) -> dict:
        return self.tabs.create(ticket, sectionId, instead)

    def place(self, **fields) -> dict:
        return self.tabs.place(**fields)

    def save_page(self, ticket, page, *, wait=False) -> dict:
        return self.tabs.save_page(ticket, page, wait=wait)

    def open_page(self, ticket, page) -> dict:
        return self.tabs.open_page(ticket, page)

    def close_page(self, ticket, page) -> dict:
        return self.tabs.close_page(ticket, page)

    def update_page(self, ticket, page) -> dict:
        return self.tabs.update_page(ticket, page)

    def search_results(self, ticket, search, text) -> dict:
        return self.tabs.save_search_results(ticket, search, text)

    def folders(self, ticket) -> dict:
        return self.orientation.focus_folders(_text(ticket))

    def resolve(self, addresses) -> dict:
        if not isinstance(addresses, list) or not all(isinstance(item, str) for item in addresses):
            raise TabError("`addresses` must be a list of alpha paths")
        return {"paths": self.orientation.locate_paths(addresses)}

    def board(self, project=None, workspace=None) -> dict:
        if (project is None) == (workspace is None):
            raise TabError("pass `project` (or `workspace`)")
        chosen = _text(project if project is not None else workspace)
        return navigator.board(self.orientation.ticket_env(), chosen)

    def assign_code(self, project=None, workspace=None, own="", inherit="") -> dict:
        if (project is None) == (workspace is None):
            raise TabError("pass `project` (or `workspace`)")
        chosen = _text(project if project is not None else workspace)
        return navigator.assign_code(self.orientation.ticket_env, self.entities,
                                     chosen, _text(own), _text(inherit))

    def open_ticket(self, **fields) -> dict:
        return self.tabs.open_ticket(**fields)
