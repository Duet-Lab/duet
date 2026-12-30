"""Line-preserving editing of the YAML frontmatter in a ticket's `INDEX.md`."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

import yaml

ADDITIONAL_PROJECTS = "additional-projects"
ADDITIONAL_WORKSPACES = ADDITIONAL_PROJECTS

# Canonical field order, used to place a field that isn't in the file yet.
FIELD_ORDER = (
    "folder-type", "ticket-type", "routine-type", "icon", "description",
    "opened", "closed", "reopened", "renamed-from", "renamed",
    ADDITIONAL_PROJECTS, "parent",
    # Written only by the branch operations (`services/tickets/branches.py`).
    "git-branch-name", "git-branch-repos", "git-parked-branches",
)

_FRONTMATTER_RE = re.compile(r"\A(\ufeff?)---[ \t]*\r?\n(.*?)^---[ \t]*(?:\r?\n|\Z)", re.S | re.M)
_FIELD_RE = re.compile(r"([A-Za-z][\w-]*)[ \t]*:(.*)")
# One entry of a map field as `set_map` writes it: an indented key without spaces or colons.
_MAP_ENTRY_RE = re.compile(r"[ \t]+([^\s:#\-][^\s:]*)[ \t]*:(.*)")


class FieldError(ValueError):
    """The requested field is not safe to interpret or replace."""


@dataclass(frozen=True)
class _Field:
    value: object
    start: int
    stop: int
    suffix: str


@dataclass
class Frontmatter:
    """The frontmatter of an `INDEX.md`, edited in place line by line.

    Lines that aren't explicitly set keep their text and order, and the body
    below the frontmatter is preserved byte for byte. A YAML round trip would
    reorder keys and reformat values, so the block is never re-serialized.
    """

    lines: list[str] = field(default_factory=list)
    body: str = ""
    bom: str = ""
    present: bool = False
    newline: str = "\n"

    opening: str = "---"
    closing: str = "---"
    final_newline: bool = True
    unclosed: bool = False
    mixed_endings: bool = False

    @classmethod
    def parse(cls, text: str) -> "Frontmatter":
        match = _FRONTMATTER_RE.match(text)
        if not match:
            return cls(body=text.removeprefix("\ufeff"), bom="\ufeff" if text.startswith("\ufeff") else "",
                       unclosed=bool(re.match(r"\A\ufeff?---[ \t]*(?:\r?\n|\Z)", text)))
        newline = "\r\n" if match.group(0).partition("\n")[0].endswith("\r") else "\n"
        endings = set(re.findall(r"\r?\n", match.group(0)))
        # Split on line feeds only. `str.splitlines` also breaks on U+2028 and
        # friends, which would let a pasted description spill into a new line
        # that then reads as another field.
        lines = [line.removesuffix("\r") for line in match.group(2).split("\n")][:-1]
        return cls(lines=lines, body=text[match.end():], bom=match.group(1),
                   present=True, newline=newline, mixed_endings=len(endings) > 1,
                   opening=match.group(0).split(newline, 1)[0].removeprefix("\ufeff"),
                   closing=text[match.end(2):match.end()].rstrip("\r\n"),
                   final_newline=match.group(0).endswith("\n"))

    def _field(self, key: str) -> _Field | None:
        """Parse just one top-level field, including continuations and flow lists.

        A legacy description may not be YAML. Never parse it as part of a
        different field. Stop at the last value token, not a trailing comment
        or a blank line between items.
        """
        if self.unclosed:
            raise FieldError("Unclosed frontmatter.")
        starts = [(i, m[1]) for i, line in enumerate(self.lines)
                  if (m := _FIELD_RE.fullmatch(line))]
        matches = [i for i, name in starts if name == key]
        if not matches:
            return None
        if len(matches) != 1:
            raise FieldError(f"Duplicate {key} field.")
        start = matches[0]
        stop = next((i for i, _ in starts if i > start), len(self.lines))
        fragment = "\n".join(self.lines[start:stop]) + "\n"
        try:
            end = fragment.index(":") + 1
            for token in yaml.scan(fragment):
                if isinstance(token, yaml.tokens.AliasToken):
                    raise FieldError(f"Aliases are not allowed in {key}.")
                if isinstance(token, (yaml.tokens.ScalarToken, yaml.tokens.FlowSequenceEndToken)):
                    end = token.end_mark.index
            data = yaml.safe_load(fragment)
        except (yaml.YAMLError, ValueError, OverflowError, RecursionError) as error:
            raise FieldError(f"Invalid YAML in {key}.") from error
        if not isinstance(data, dict) or list(data) != [key]:
            raise FieldError(f"Invalid {key} field.")
        # Token indexes count characters. Only a physical LF separates file lines.
        consumed = fragment[:end].rstrip("\n")
        last = start + consumed.count("\n")
        suffix = fragment[len(consumed):].partition("\n")[0]
        return _Field(data[key], start, last + 1, suffix if "#" in suffix else "")

    def additional_projects(self) -> list[str] | None:
        field = self._field(ADDITIONAL_PROJECTS)
        if field is None:
            return None
        value = field.value
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise FieldError(f"Expected an array of strings in {ADDITIONAL_PROJECTS}.")
        return value

    additional_workspaces = additional_projects

    def scalar_field(self, key: str) -> str | None:
        field = self._field(key)
        if field is None:
            return None
        value = field.value
        if value is None and key in ("parent", "routine-type"):
            return None
        if not isinstance(value, str):
            raise FieldError(f"Expected a string in {key}.")
        return value

    def _span(self, key: str) -> tuple[int, int] | None:
        """Return the line range of a field, including its list items."""
        if key == ADDITIONAL_WORKSPACES:
            try:
                field = self._field(key)
            except FieldError:
                # An unrelated insertion must not split a damaged array.
                return None
            return (field.start, field.stop) if field else None
        for i, line in enumerate(self.lines):
            match = _FIELD_RE.fullmatch(line.rstrip())
            if match and match.group(1) == key:
                end = i + 1
                while end < len(self.lines) and self.lines[end][:1] in (" ", "\t", "-"):
                    end += 1
                return i, end
        return None

    def keys(self) -> list[str]:
        found = []
        for line in self.lines:
            match = _FIELD_RE.fullmatch(line.rstrip())
            if match and line[:1] not in (" ", "\t", "-"):
                found.append(match.group(1))
        return found

    def get_list(self, key: str) -> list[str]:
        """Return a field's values: empty, a single value, or the list items."""
        if key == ADDITIONAL_WORKSPACES:
            return self.additional_workspaces() or []
        span = self._span(key)
        if span is None:
            return []
        start, end = span
        inline = _FIELD_RE.fullmatch(self.lines[start].rstrip()).group(2).strip()
        if inline.startswith("[") and inline.endswith("]"):
            values = [parse_scalar(part) for part in inline[1:-1].split(",")]
        elif end > start + 1:
            values = [parse_scalar(line.strip()[1:]) for line in self.lines[start + 1:end]
                      if line.strip().startswith("-")]
        else:
            values = [parse_scalar(inline)]
        return [value for value in values if value is not None]

    def get_map(self, key: str) -> dict[str, str]:
        """Return a field whose value is a mapping of plain `name: value` lines.

        Only the shape `set_map` writes is read: one indented `name: value`
        line per entry. Entries without a value are skipped.
        """
        span = self._span(key)
        if span is None:
            return {}
        start, end = span
        found: dict[str, str] = {}
        for line in self.lines[start + 1:end]:
            # Keys are repo aliases, not field names: `Igor.source` and `1repo` are valid.
            match = _MAP_ENTRY_RE.fullmatch(line.rstrip())
            if not match:
                continue
            value = parse_scalar(match.group(2))
            if value is not None:
                found[match.group(1)] = value
        return found

    def set_map(self, key: str, mapping: dict[str, str] | None) -> None:
        """Set a field to a mapping, one indented `name: value` line per entry.

        None or an empty mapping removes the field.
        """
        if not mapping:
            self.set(key, None)
            return
        new = [f"{key}:"] + [f"  {name}: {format_scalar(value)}"
                             for name, value in mapping.items()]
        span = self._span(key)
        if span is not None:
            self.lines[span[0]:span[1]] = new
            return
        at = self._insertion_point(key)
        self.lines[at:at] = new

    def get(self, key: str) -> str | None:
        values = self.get_list(key)
        return values[0] if values else None

    def set(self, key: str, value: str | list[str] | None, raw: bool = False) -> None:
        """Set a field.

        None removes the field, a single value is written inline, and
        multiple values are written as a list. Pass `raw=True` to write the
        value verbatim, e.g. for the `null` keyword.
        """
        if key == ADDITIONAL_WORKSPACES:
            lines = []
            if value is not None:
                if not isinstance(value, list):
                    raise FieldError(f"Expected an array in {key}.")
                lines = [f"{key}:"] if value else [f"{key}: []"]
                lines.extend(f"  - {json.dumps(item, ensure_ascii=False)}" for item in value)
            previous = self._field(key)
            if previous:
                if previous.suffix:
                    if lines:
                        lines[0] += previous.suffix
                    else:
                        lines.append(previous.suffix.lstrip())
                self.lines[previous.start:previous.stop] = lines
            elif lines:
                at = self._insertion_point(key)
                self.lines[at:at] = lines
            return
        if isinstance(value, list) and len(value) == 1:
            value = value[0]
        if value is None:
            new: list[str] = []
        elif isinstance(value, list):
            new = [f"{key}:"] + [f"  - {format_scalar(item)}" for item in value]
        elif value == "":
            new = [f"{key}:"]
        else:
            new = [f"{key}: {value if raw else format_scalar(value)}"]
        if key == "parent":
            parent = self._field(key)
            span = (parent.start, parent.stop) if parent else None
        else:
            span = self._span(key)
        if span is not None:
            self.lines[span[0]:span[1]] = new
            return
        at = self._insertion_point(key)
        self.lines[at:at] = new

    def _insertion_point(self, key: str) -> int:
        """Where a new field goes: right after the nearest known field that precedes it."""
        if key not in FIELD_ORDER:
            return len(self.lines)
        position = FIELD_ORDER.index(key)
        for earlier in reversed(FIELD_ORDER[:position]):
            if (span := self._span(earlier)) is not None:
                return span[1]
        for later in FIELD_ORDER[position + 1:]:
            if (span := self._span(later)) is not None:
                return span[0]
        return len(self.lines)

    def text(self) -> str:
        """The frontmatter block with `\n` line endings, for display."""
        return "".join(f"{line}\n" for line in ["---", *self.lines, "---"])

    def render(self) -> str:
        """The whole file, with the frontmatter in the file's own line endings."""
        header = self.newline.join([self.opening, *self.lines, self.closing])
        return self.bom + header + (self.newline if self.final_newline else "") + self.body


def parse_scalar(raw: str) -> str | None:
    value = raw.strip()
    if len(value) >= 2 and value[0] == value[-1] == '"':
        try:
            return json.loads(value)
        except ValueError:
            return value[1:-1]
    if len(value) >= 2 and value[0] == value[-1] == "'":
        return value[1:-1].replace("''", "'")
    value = re.sub(r"\s+#.*$", "", value).strip()
    return None if value in ("", "null", "~") else value


def format_scalar(value: str) -> str:
    """Quote a value only if YAML would otherwise read it back differently."""
    is_plain = (
        value == value.strip()
        and not re.search(r": |\s#|[\n\"]", value)
        and not value.endswith(":")
        and value[:1] not in "!&*-?|>'%@`[]{},#"
        and value not in ("null", "~", "true", "false")
    )
    return value if is_plain else json.dumps(value, ensure_ascii=False)
