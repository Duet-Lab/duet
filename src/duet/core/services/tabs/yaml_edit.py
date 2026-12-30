"""Change one top-level key of a YAML file and leave the rest as a person wrote it."""

from __future__ import annotations

import re
from dataclasses import dataclass

import yaml

from duet.core.services.tickets.frontmatter import format_scalar


# The bar asks for every tab each couple of seconds, and the C parser is several times
# faster. `set_key` needs exact positions in the text, so it keeps the Python one.
_Loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


class YamlFileError(ValueError):
    """The file is not a YAML mapping this code can read or edit safely."""


def load_mapping(text: str) -> dict:
    """Read a YAML mapping. Raises `YamlFileError` for anything else, an empty file included."""
    loader = _Loader(text)
    try:
        node = loader.get_single_node()
        if not isinstance(node, yaml.MappingNode):
            raise YamlFileError("expected a YAML mapping")
        keys = [key.value for key, _ in node.value]
        for key in keys:
            if keys.count(key) > 1:
                raise YamlFileError(f"`{key}` is set twice")
        data = loader.construct_document(node)
        if not isinstance(data, dict):  # `!!set` is a mapping node too.
            raise YamlFileError("expected a YAML mapping")
        return data
    except yaml.YAMLError as error:
        mark = getattr(error, "problem_mark", None)
        where = f" on line {mark.line + 1}" if mark else ""
        raise YamlFileError(f"invalid YAML{where}") from error
    except (ValueError, OverflowError, RecursionError) as error:
        if isinstance(error, YamlFileError):
            raise
        raise YamlFileError(str(error) or "invalid YAML") from error
    finally:
        loader.dispose()


def set_key(text: str, key: str, value: str | list[str] | dict[str, str] | None,
            notes: dict[str, ListNote] | None = None) -> str:
    """Return `text` with a top-level key set to a string, a list, or a mapping, or removed for None.

    Other keys, comments, and line endings stay. Inside a list, comments go with
    their items: those in `notes`, by default the ones the file has now. The result is parsed again, so
    an unusual layout is refused rather than damaged.
    """
    expected = load_mapping(text)
    newline = "\r\n" if "\r\n" in text else "\n"
    if value is None:
        rendered = None
        expected.pop(key, None)
    else:
        rendered = _render(value, newline, list_notes(text) if notes is None else notes)
        expected[key] = yaml.safe_load(f"value:{rendered}")["value"]

    entry = next(((name, node) for name, node in yaml.compose(text, Loader=yaml.SafeLoader).value
                  if name.value == key), None)
    if entry is None:
        if rendered is None:
            return text
        edited = text + ("" if text.endswith("\n") else newline) + f"{key}:{rendered}{newline}"
    elif rendered is None:
        start = text.rfind("\n", 0, entry[0].start_mark.index) + 1
        stop = text.find("\n", _end(entry[1], text))
        edited = text[:start] + ("" if stop == -1 else text[stop + 1:])
    else:
        colon = text.index(":", entry[0].end_mark.index)
        edited = text[:colon + 1] + rendered + text[_end(entry[1], text):]

    # A file whose last key is gone is an empty mapping, not a broken one.
    if (load_mapping(edited) if edited.strip() or expected else {}) != expected:
        raise YamlFileError(f"`{key}` can't be changed without rewriting the file")
    return edited


@dataclass(frozen=True)
class ListNote:
    """The comments of one list item: on the lines above it and at the end of its own."""

    above: tuple[str, ...] = ()
    beside: str = ""


def list_notes(text: str) -> dict[str, ListNote]:
    """The comments of every plain item of the block lists in a file, by item."""
    notes, above = {}, []
    for line in text.splitlines():
        item = re.fullmatch(r"""\s*-\s+["']?([^\s"'#]+)["']?(\s+#.*)?""", line)
        if line.strip().startswith("#"):
            above.append(line.strip())
            continue
        if item and (above or item.group(2)):
            notes[item.group(1)] = ListNote(tuple(above), (item.group(2) or "").rstrip())
        above = []
    return notes


def _render(value: str | list[str] | dict[str, str], newline: str, notes: dict[str, ListNote]) -> str:
    if isinstance(value, str):
        return f" {format_scalar(value)}"
    if isinstance(value, dict):
        return "".join(f"{newline}  {key}: {format_scalar(item)}" for key, item in value.items()) or " {}"
    lines = []
    for item in value:
        note = notes.get(item, ListNote())
        lines += [f"  {comment}" for comment in note.above] + [f"  - {format_scalar(item)}{note.beside}"]
    return "".join(newline + line for line in lines) if lines else " []"


def _end(node: yaml.Node, text: str) -> int:
    """Where a value ends. The own mark of a block list or mapping lies after the comments that follow it.

    The comment beside the last item belongs to that item, not to what follows the list.
    """
    if isinstance(node, yaml.CollectionNode) and not node.flow_style and node.value:
        last = node.value[-1]
        end = _end(last[1] if isinstance(node, yaml.MappingNode) else last, text)
        beside = re.compile(r"[ \t]+#[^\r\n]*").match(text, end)
        return beside.end() if beside else end
    return node.end_mark.index
