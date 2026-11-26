"""Readable rendering of an aggregation pipeline as a commented mongosh script.

The pipeline builders mark parts of the pipeline, and the pipeline that is executed is
not affected: marked dicts are normal dicts (same BSON, JSON and equality). The renderer
uses the marks to

* put a comment above every stage,
* move marked sub-expressions with a name (a filter, a column) into ``const`` definitions,
* write repeated building blocks as calls of small JavaScript helper functions that are
  defined, and commented, once. The helper's body is generated from the very same Python
  builder, with :class:`Param` placeholders for its arguments.
"""

import functools
import inspect
import json
import re
from collections.abc import Callable
from typing import Any

WIDTH = 80  # try to keep lines (before indentation) within this many characters
_IDENTIFIER = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]*$")


class Param:
    """Placeholder for an argument while the body of a helper function is generated."""

    def __init__(self, name: str) -> None:
        self.name = name

    def __repr__(self) -> str:
        return self.name


class Helper:
    def __init__(self, name: str, note: str, fn: Callable[..., dict[str, Any]]) -> None:
        self.name = name
        self.note = note
        self.fn = fn
        self.params = list(inspect.signature(fn).parameters)


class Tagged(dict):
    """A dict with an optional comment, an optional variable name and an optional call.

    ``call`` is ``(helper, args)``: the dict is what ``helper.fn(*args)`` returned and is
    written as ``helper(args)`` in the script.
    """

    note: str | None = None
    name: str | None = None
    call: tuple[Helper, tuple[Any, ...]] | None = None


def tag(expr: dict[str, Any], note: str | None = None, name: str | None = None) -> Tagged:
    tagged = Tagged(expr)
    tagged.note = note
    tagged.name = name
    tagged.call = getattr(expr, "call", None)
    return tagged


def helper(name: str, note: str) -> Callable[[Callable[..., dict[str, Any]]], Callable[..., Tagged]]:
    """Make a pipeline builder a named helper: its results are written as calls."""

    def decorate(fn: Callable[..., dict[str, Any]]) -> Callable[..., Tagged]:
        spec = Helper(name, note, fn)

        @functools.wraps(fn)
        def call(*args: Any) -> Tagged:
            result = tag(fn(*args))
            result.call = (spec, args)
            return result

        return call

    return decorate


def variable_name(text: str) -> str:
    """A valid, ASCII-only JavaScript identifier for ``text``."""
    return re.sub(r"[^A-Za-z0-9_]", "_", text)


def _comment_lines(note: str, indent: str) -> list[str]:
    # Names come from the user: collapse anything that could end a ``//`` comment early
    # (newlines, U+2028/U+2029, control characters) so a comment can never contain code.
    clean = "".join(ch if ch.isprintable() else " " for ch in note)
    return [f"{indent}// {' '.join(clean.split())}"]


def _json(value: Any) -> str:
    # Keep non-ASCII text readable, but escape the two characters that are line
    # terminators in JavaScript so no string literal can span lines.
    text = json.dumps(value, ensure_ascii=False)
    return text.replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")


def _key(key: str) -> str:
    return key if _IDENTIFIER.match(key) else _json(key)


def _scalar(value: Any) -> str:
    if isinstance(value, Param):
        return value.name
    return _json(value)


def _noted(value: Any) -> bool:
    """True when a comment has to be printed right where ``value`` is."""
    return isinstance(value, Tagged) and bool(value.note) and not value.name and not value.call


def _items(value: Any) -> tuple[str, str, list[tuple[str | None, Any]]]:
    """Opening text, closing text and (key, item) pairs of a container or call."""
    if isinstance(value, Tagged) and value.call:
        spec, args = value.call
        return f"{spec.name}(", ")", [(None, a) for a in args]
    if isinstance(value, dict):
        return "{", "}", list(value.items())
    return "[", "]", [(None, v) for v in value]


def _is_container(value: Any) -> bool:
    return isinstance(value, (dict, list, tuple))


class _Renderer:
    def __init__(self) -> None:
        self.helpers: list[tuple[str, str]] = []  # note, definition
        self._helper_names: set[str] = set()
        self.definitions: list[tuple[str, str | None, str]] = []  # name, note, body
        self._names: dict[int, str] = {}
        self._taken: set[str] = set()

    def define_helper(self, spec: Helper) -> None:
        if spec.name in self._helper_names:
            return
        self._helper_names.add(spec.name)
        # Nested helpers are defined while the body is rendered, so they come first.
        body = self.block(spec.fn(*[Param(p) for p in spec.params]), 0)
        if body.startswith("{"):
            body = f"({body})"  # an arrow function returning an object literal
        definition = f"const {spec.name} = ({', '.join(spec.params)}) => {body};"
        self.helpers.append((spec.note, definition))

    def reference(self, tagged: Tagged) -> str:
        """Name of the ``const`` holding ``tagged``; defines it on first use."""
        if id(tagged) in self._names:
            return self._names[id(tagged)]
        body = self.block(tagged, 0)  # defines nested names first, so they come earlier
        base = variable_name(tagged.name or "part")
        name, n = base, 1
        while name in self._taken:
            n += 1
            name = f"{base}_{n}"
        self._taken.add(name)
        self._names[id(tagged)] = name
        self.definitions.append((name, tagged.note, body))
        return name

    def value(self, value: Any, level: int) -> str:
        if isinstance(value, Tagged) and value.name:
            return self.reference(value)
        return self.block(value, level)

    def block(self, value: Any, level: int) -> str:
        """Render ``value`` (ignoring its own name); the first line is not indented."""
        if not _is_container(value):
            return _scalar(value)
        if isinstance(value, Tagged) and value.call:
            self.define_helper(value.call[0])
        open_, close, items = _items(value)
        if not items:
            return open_ + close
        flat = self._flat(value)
        if flat is not None and len(flat) + 2 * level <= WIDTH:
            return flat
        if isinstance(value, Tagged) and value.call and len(items) == 1:
            argument = items[0][1]
            if _is_container(argument) and not _noted(argument):
                return open_ + self.value(argument, level) + close  # asArray({ ... })
        inner = "  " * (level + 1)
        lines = [open_]
        for key, item in items:
            if _noted(item):
                lines += _comment_lines(item.note, inner)
            prefix = f"{_key(key)}: " if key is not None else ""
            lines.append(f"{inner}{prefix}{self.value(item, level + 1)},")
        lines.append("  " * level + close)
        return "\n".join(lines)

    def _flat(self, value: Any, top: bool = True) -> str | None:
        """One-line form of ``value``, or None when a comment has to be printed inside."""
        if not top and isinstance(value, Tagged) and value.name:
            return self.reference(value)
        if not _is_container(value):
            return _scalar(value)
        if isinstance(value, Tagged) and value.call:
            self.define_helper(value.call[0])
        open_, close, items = _items(value)
        parts = []
        for key, item in items:
            flat = None if _noted(item) else self._flat(item, top=False)
            if flat is None:
                return None
            parts.append(f"{_key(key)}: {flat}" if key is not None else flat)
        if not parts:
            return open_ + close
        if open_ == "{":
            return "{ " + ", ".join(parts) + " }"
        return open_ + ", ".join(parts) + close


def render(pipeline: list[dict[str, Any]], *, database: str, collection: str) -> str:
    """A mongosh script: helpers and named parts first, then the pipeline stage by stage."""
    renderer = _Renderer()
    stages = []
    for number, stage in enumerate(pipeline, 1):
        note = getattr(stage, "note", None)
        lines = _comment_lines(f"{number}. {note}", "  ") if note else []
        lines.append(f"  {renderer.block(stage, 1)},")
        stages.append("\n".join(lines))

    sections = [
        "// mongosh script. The pipeline is the same as in the JSON view, only written out\n"
        "// stage by stage with comments, and with the repeated parts moved into helpers."
    ]
    if renderer.helpers:
        sections.append("// ----- Helper functions: building blocks used below -----")
        for note, definition in renderer.helpers:
            sections.append("\n".join([*_comment_lines(note, ""), definition]))
    if renderer.definitions:
        sections.append("// ----- Filters and columns -----")
        for name, note, body in renderer.definitions:
            sections.append("\n".join([*(_comment_lines(note, "") if note else []), f"const {name} = {body};"]))
    sections.append("// ----- The pipeline -----")
    target = f"db.getSiblingDB({_json(database)}).getCollection({_json(collection)})"
    sections.append(target + ".aggregate([\n" + "\n".join(stages) + "\n]);")
    return "\n\n".join(sections) + "\n"
