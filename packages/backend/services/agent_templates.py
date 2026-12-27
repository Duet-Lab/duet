"""Render instruction templates with Chevron and Duet-owned file lookup."""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path, PureWindowsPath

import chevron
import yaml
from chevron.tokenizer import ChevronError, tokenize

from .at_paths import AtPathError, parse_at_path


class AgentDeployError(Exception):
    """A diagnostic shared by the MCP and HTTP entry points."""

    code = "AGENT_BUILD_ERROR"
    status = 422

    def __init__(self, source: str, reason: str):
        super().__init__(f"Error: {source}: {reason}")
        self.reason = reason


class AgentInstallError(AgentDeployError):
    code = "AGENT_INSTALL_ERROR"
    status = 500


_FENCE = re.compile(r"^---[ \t]*(?:\n|$)", re.MULTILINE)
_PART_PREFIX_RE = re.compile(r"^(?:H([234])|(TXT))-.+\.md$")
_ATX_HEADING_RE = re.compile(r"^(#{1,6})[ \t]+\S", re.MULTILINE)
_CODE_FENCE_RE = re.compile(r"^(`{3,}|~{3,})")


def frontmatter(text: str, ref: str) -> tuple[dict, str]:
    """Split the leading YAML header. Never split on a Markdown rule in the body."""
    opening = _FENCE.match(text)
    if not opening:
        return {}, text
    closing = _FENCE.search(text, opening.end())
    if not closing:
        raise AgentDeployError(ref, "unclosed frontmatter")
    raw_block = text[opening.end():closing.start()]
    try:
        meta = yaml.safe_load(raw_block)
    except (yaml.YAMLError, ValueError, TypeError, OverflowError) as exc:
        hint = (
            " (quote alpha paths that start with '@', e.g. \"@Project/...\")"
            if isinstance(exc, yaml.YAMLError) and "@" in raw_block
            else ""
        )
        raise AgentDeployError(ref, f"invalid YAML frontmatter: {exc}{hint}") from exc
    if meta is not None and not isinstance(meta, dict):
        raise AgentDeployError(ref, "frontmatter must be a mapping")
    return meta or {}, text[closing.end():]


def _strip_code_fences(text: str) -> str:
    out: list[str] = []
    in_fence = False
    marker = ""
    for line in text.splitlines():
        stripped = line.lstrip()
        if not in_fence:
            match = _CODE_FENCE_RE.match(stripped)
            if match:
                in_fence = True
                marker = match.group(1)
                continue
            out.append(line)
        elif stripped.startswith(marker[0] * len(marker)) and not stripped[len(marker):].strip():
            in_fence = False
    return "\n".join(out)


def _flatten_literals(tokens: list[tuple[str, object]], partials: dict[str, list]) -> str:
    chunks: list[str] = []
    for tag, val in tokens:
        if tag == "literal" and isinstance(val, str):
            chunks.append(val)
        elif tag == "partial" and isinstance(val, str) and val in partials:
            chunks.append(_flatten_literals(partials[val], partials))
    return "".join(chunks)


def _check_part_outline(ref: str, tokens: list[tuple[str, object]], partials: dict[str, list]) -> None:
    """Enforce `H2-`, `H3-`, `H4-`, or `TXT-` filename prefix and heading invariant in `parts/`."""
    filename = ref.rsplit("/", 1)[-1]
    match = _PART_PREFIX_RE.match(filename)
    if not match:
        raise AgentDeployError(
            ref,
            "files in parts/ must encode their top outline element in the filename prefix: "
            "H2-<name>.md, H3-<name>.md, H4-<name>.md, or TXT-<name>.md",
        )
    flat = _strip_code_fences(_flatten_literals(tokens, partials))
    headings = [len(m.group(1)) for m in _ATX_HEADING_RE.finditer(flat)]
    if match.group(2) == "TXT":
        if headings:
            raise AgentDeployError(
                ref,
                f"TXT- part must not contain Markdown headings (found H{min(headings)})",
            )
        return
    level = int(match.group(1))
    first_line = next((ln for ln in flat.splitlines() if ln.strip()), "")
    first_heading = _ATX_HEADING_RE.match(first_line)
    if not first_heading or len(first_heading.group(1)) != level:
        raise AgentDeployError(
            ref,
            f"H{level}- part must open with a level-{level} heading ('{'#' * level} ...')",
        )
    if headings and min(headings) < level:
        raise AgentDeployError(
            ref,
            f"H{level}- part cannot contain a higher-level heading (found H{min(headings)})",
        )


def canonical(ref: str) -> str:
    try:
        address = parse_at_path(ref)
    except AtPathError as exc:
        raise AgentDeployError(ref, exc.code) from exc
    return f"@{address.head}" + (f"/{address.rest}" if address.rest else "")


def include_ref(parent: str, name: str) -> str:
    if name.startswith("@"):
        return canonical(name)
    if not name or PureWindowsPath(name).anchor or "/" not in parent:
        raise AgentDeployError(parent, f"invalid relative partial {name!r}")
    return canonical(parent.rsplit("/", 1)[0] + "/" + name)


class _Lookup(str):
    """A single, opaque Chevron key carrying the original JSON path and file.

    Chevron still owns section truth, iteration, padding and lexical scopes.
    It never interprets the user's segments as Python attribute names.
    """

    def __new__(cls, source: str, expression: str):
        key = super().__new__(cls, f":{source}:{expression}:")
        key.source = source
        key.expression = expression
        return key

    def split(self, sep=None, maxsplit=-1):
        return [self] if sep == "." else super().split(sep, maxsplit)

    def resolve(self, obj):
        value = obj
        for segment in self.expression.split("."):
            if isinstance(value, dict):
                value = dict.__getitem__(value, segment)
            elif isinstance(value, list) and segment.isascii() and segment.isdecimal():
                value = list.__getitem__(value, int(segment))
            else:
                raise KeyError(segment)
        return value


class _Object(dict):
    def __getitem__(self, key):
        return key.resolve(self) if isinstance(key, _Lookup) else super().__getitem__(key)


class _Array(list):
    def __getitem__(self, key):
        return key.resolve(self) if isinstance(key, _Lookup) else super().__getitem__(key)


def _json_scope(value):
    if isinstance(value, dict):
        return _Object((k, _json_scope(v)) for k, v in value.items())
    if isinstance(value, list):
        return _Array(map(_json_scope, value))
    return value


class _Undefined:
    def __getitem__(self, key: _Lookup):
        raise AgentDeployError(key.source, f"undefined template variable {key.expression!r}")


class Templates:
    def __init__(self, resolve: Callable[[str], Path]):
        self.resolve = resolve
        self.partials: dict[str, list] = {}
        self.files: dict[Path, str] = {}
        self.dependencies: set[str] = set()

    def text(self, ref: str) -> str:
        canonical_ref = canonical(ref) if ref.startswith("@") else ref
        self.dependencies.add(canonical_ref)
        path = self.resolve(ref)
        if path not in self.files:
            if not path.is_file():
                raise AgentDeployError(ref, "expected a regular Markdown file")
            try:
                self.files[path] = path.read_text(encoding="utf-8")
            except (OSError, UnicodeError) as exc:
                raise AgentDeployError(ref, f"cannot read UTF-8 source: {exc}") from exc
        return self.files[path]

    def _tokens(self, ref, text, chain):
        path = self.resolve(ref).resolve()
        if path in chain.values():
            raise AgentDeployError(ref, "partial cycle: " + " -> ".join([*chain, ref]))
        chain = {**chain, ref: path}
        try:
            tokens = list(tokenize(text))
        except (ChevronError, IndexError, ValueError) as exc:
            raise AgentDeployError(ref, f"invalid Mustache template: {exc}") from exc
        result = []
        for tag, name in tokens:
            if tag == "partial":
                name = include_ref(ref, name)
                if name not in self.partials:
                    _, body = frontmatter(self.text(name), name)
                    self.partials[name] = self._tokens(name, body, chain)
                    if "/parts/" in name:
                        _check_part_outline(name, self.partials[name], self.partials)
            else:
                if tag == "variable":
                    # Markdown instruction templates never HTML-escape variables.
                    tag = "no escape"
                if tag in {"no escape", "section", "inverted section", "end"} and name != ".":
                    name = _Lookup(ref, name)
            result.append((tag, name))
        return result

    def render(self, ref: str, context: dict, *, body_only=False) -> str:
        try:
            text = self.text(ref)
            if body_only:
                _, text = frontmatter(text, ref)
            tokens = self._tokens(ref, text, {})
            if "/parts/" in ref:
                _check_part_outline(canonical(ref) if ref.startswith("@") else ref, tokens, self.partials)
            scopes = [_json_scope(context), _Undefined()] if context else [_Undefined()]
            return chevron.render(tokens, scopes=scopes,
                                  partials_dict=self.partials, partials_path=None)
        except AgentDeployError:
            raise
        except Exception as exc:
            raise AgentDeployError(ref, f"cannot render template: {exc}") from exc
