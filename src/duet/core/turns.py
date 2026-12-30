"""Stateless turn formatting for clients."""

from html import escape


_PLAN_FORMATS = ("md", "html", "line", "plain")

_PLAN_MARKS = {"done": "\u2705", "current": "\u23f3", "pending": "\u2b1c"}


def turn_plan(items: list[str], current: int = 0, fmt: str = "md") -> str:
    """Render the plan for the current turn.

    Prototype. Stateless by design: a plan lives for exactly one turn and is
    rebuilt on every call, so nothing is stored between calls.

    Steps close strictly in order, so the state is one index: everything
    before `current` is done, everything after it is pending. An out-of-order
    state cannot be expressed.

    Args:
        items: The turn's steps, in the order they are closed.
        current: Index of the step in progress. Pass len(items) when every
            step is closed.
        fmt: Output shape. "md" is a heading plus a Markdown checklist;
            "html" is the same as an HTML fragment; "line" puts the whole
            plan on one line; "plain" is one unadorned line per step with no
            heading, for clients whose preview box is a few lines tall.

    Returns text. Declared unstructured on purpose: a structured return
    would add an output schema, and the client then shows the
    {"result": ...} envelope instead of the text.
    """
    if not isinstance(items, list) or not all(isinstance(item, str) for item in items):
        raise ValueError("items must be a list of strings")
    if type(current) is not int:
        raise ValueError("current must be an integer")
    if not items:
        raise ValueError("items must not be empty")
    if not 0 <= current <= len(items):
        raise ValueError(f"current must be between 0 and {len(items)}, got {current}")
    if fmt not in _PLAN_FORMATS:
        raise ValueError(f"fmt must be one of {', '.join(_PLAN_FORMATS)}, got {fmt!r}")

    if current >= len(items):
        title = f"Turn plan: all {len(items)} steps done"
    else:
        title = f"Turn plan: step {current + 1} of {len(items)}"

    def state(index: int) -> str:
        if index < current:
            return "done"
        return "current" if index == current else "pending"

    if fmt == "plain":
        rows = []
        for index, item in enumerate(items):
            mark = _PLAN_MARKS[state(index)]
            rows.append(f"{mark} {item}")
        return "\n".join(rows)

    if fmt == "line":
        parts = [f"**{title}**"]
        for index, item in enumerate(items):
            mark = _PLAN_MARKS[state(index)]
            if state(index) == "done":
                parts.append(f"{mark} ~~{item}~~")
            elif state(index) == "current":
                parts.append(f"{mark} **{item}**")
            else:
                parts.append(f"{mark} {item}")
        return " · ".join(parts)

    if fmt == "html":
        rows = []
        for index, item in enumerate(items):
            text = escape(item)
            mark = _PLAN_MARKS[state(index)]
            if state(index) == "done":
                rows.append(f"  <li>{mark} <s>{text}</s></li>")
            elif state(index) == "current":
                rows.append(f"  <li>{mark} <b>{text}</b> \u2190 now</li>")
            else:
                rows.append(f"  <li>{mark} {text}</li>")
        body = "\n".join(rows)
        return f"<h3>{escape(title)}</h3>\n<ul>\n{body}\n</ul>"

    lines = [f"### {title}", ""]
    for index, item in enumerate(items):
        if state(index) == "done":
            lines.append(f"- [x] ~~{item}~~")
        elif state(index) == "current":
            lines.append(f"- [ ] **{item}** \u2190 now")
        else:
            lines.append(f"- [ ] {item}")
    return "\n".join(lines)


_REPORT_EXAMPLE = "### PPUAA — R18"


def turn_report(report: str) -> str:
    """Show one agent report on how the answer to the user was prepared.

    Prototype. One call shows one report in free-form Markdown; what the
    report contains is decided by the caller, not by the tool. The report is
    returned unchanged, so the client displays it next to the answer.

    The first non-empty line must be a level-3 heading with text, for example:

    ```markdown
    ### PPUAA — R18

    **Parse.** The question is who sets the report format. It asks for an answer, not an action.

    **Plan.** Answer by separating what the tool sets from what the agent sets.
    ```

    Args:
        report: The report in Markdown, starting with a "### " heading.

    Returns text. Declared unstructured on purpose: a structured return
    would add an output schema, and the client then shows the
    {"result": ...} envelope instead of the text.
    """
    if not isinstance(report, str):
        raise ValueError("report must be text")
    first = next((line for line in report.splitlines() if line.strip()), None)
    if first is None or not first.startswith("### ") or not first[4:].strip():
        raise ValueError(
            "report must start with a level-3 heading: the first non-empty "
            "line begins with exactly '### ' followed by text, "
            f"e.g. '{_REPORT_EXAMPLE}'"
        )
    return report
