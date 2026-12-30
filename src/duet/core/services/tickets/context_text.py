"""Render ticket context as data, not as additional Markdown instructions."""

import re
import unicodedata

from duet.core.services.tickets.frontmatter import ADDITIONAL_PROJECTS
from duet.core.services.tickets.workspaces import EffectiveWorkspaces, Issue


def plain(value: str) -> str:
    value = re.sub(r"(?i)\b[a-z][a-z0-9+.-]*://[^\s]+", "[URL omitted]", value)
    return "".join(f"\\u{ord(c):04x}" if unicodedata.category(c) in {"Cc", "Cf", "Zl", "Zp", "Cs"}
                   else c for c in value)


def ticks(text: str, minimum: int = 1) -> str:
    return "`" * max(minimum, 1 + max(map(len, re.findall(r"`+", text)), default=0))


def code(value: str) -> str:
    text = plain(value)
    delimiter = ticks(text)
    if text.startswith("`") or text.endswith("`"):
        text = f" {text} "
    return delimiter + text + delimiter


def additional_lines(result: EffectiveWorkspaces, number: str) -> list[str]:
    """One line for the list, or nothing when the ticket has only its owner."""
    if result.addresses == []:
        return []
    items = "unknown" if result.addresses is None else ", ".join(map(code, result.addresses))
    if result.source and result.source != number:
        items += f" (inherited from {code('@' + result.source)})"
    return [f"**Additional projects:** {items}."]


def issue_line(issue: Issue) -> str:
    return f"* {code('@' + issue.number + '/INDEX.md')} ({code(issue.field)}): {issue.message}"


def address_issue(source: str, address: str, problem: str) -> Issue:
    return Issue(source, ADDITIONAL_PROJECTS, f"{problem.rstrip('.')} {code(address)}.")
