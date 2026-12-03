"""A reference record binds its Syntax name and Default value in the same section."""

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from itertools import groupby

from hearth.answers.passages.blocks import Block, blocks
from hearth.answers.passages.budget import Budget
from hearth.output.sections import strip_links

_FIELD = re.compile(r"^(syntax|default|context)(?:\s*:\s*\|?|\s*\|)\s*(.*)", re.I)
_NAME = re.compile(r"[A-Za-z]\w*(?:[.-]\w+)*", re.ASCII)
_QUOTED = re.compile(r"""(["'])(?:\\.|(?!\1).)*(?:\1|$)""")
_PARAMETER = re.compile(r"(?<![^\s,])([a-zA-Z][\w.-]*)=(?!=)", re.ASCII)
_HELPERS = frozenset({
    "a", "an", "the", "what", "is", "are", "of", "for", "in", "on", "by", "does",
    "to", "default", "defaults", "value", "setting", "directive", "parameter",
})  # fmt: skip


@dataclass(frozen=True, slots=True)
class _Field:
    label: str
    value: str
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class _Default:
    syntax: str
    value: str
    start: int
    end: int
    scope: str


def _fields(items: Iterable[tuple[int, Block]]) -> Iterator[_Field]:
    waiting = ""
    first = 0
    for i, block in items:
        for line in block.text.splitlines():
            text = strip_links(line).strip().strip("|").strip()
            if not text or text.startswith(("```", "~~~")) or re.fullmatch(r"[|: -]+", text):
                continue
            if block.kind != "code" and (label := _FIELD.match(text.replace("**", ""))):
                waiting, first, text = label[1].lower(), i, label[2]
            if waiting and text:
                yield _Field(waiting, text.strip("`* "), first, i)
                waiting = ""


def _records(page: tuple[Block, ...]) -> Iterator[_Default]:
    for path, items in groupby(enumerate(page), key=lambda item: item[1].path):
        syntax: _Field | None = None
        default: _Field | None = None
        context = ""
        end = 0
        for field in _fields(items):
            if field.label == "syntax":
                if syntax and default:
                    yield _Default(syntax.value, default.value, syntax.start, end, context)
                syntax, default, context = field, None, " ".join(h.title for h in path)
            elif field.label == "default":
                default, end = field, field.end
            elif field.label == "context" and default:
                end, context = field.end, context + " " + field.value
        if syntax and default:
            yield _Default(syntax.value, default.value, syntax.start, end, context)


def _names(text: str) -> set[str]:
    return {w.casefold() for w in _NAME.findall(text.replace(r"\_", "_"))}


def _matches(record: _Default, asked: set[str]) -> bool:
    name = _NAME.match(record.syntax)
    if not name:
        return False
    parameters = {p.casefold() for p in _PARAMETER.findall(_QUOTED.sub('""', record.value))}
    # "timeout for Birch" must not bind timeout=75 in Amber's defaults.
    return bool(asked & (parameters | {name[0].casefold()})) and asked <= (
        _names(record.syntax + " " + record.scope) | parameters
    )


def missing_default(page: tuple[Block, ...], query: str, shown: str, limit: int) -> tuple[int, ...]:
    """Reserve only a unique, fitting record whose printed default the excerpt missed."""
    asked = _names(query) - _HELPERS
    matches = [r for r in _records(page) if _matches(r, asked)]
    if len(matches) != 1:
        return ()
    record = matches[0]
    # A value containing the requested name or assignment identifies itself. For a
    # plain value such as "off", check which record the excerpt attributes it to.
    whole_value = rf"(?<![\w.-]){re.escape(record.value)}(?![\w.-])"
    if re.search(whole_value, shown) and (
        asked & _names(record.value)
        or any(
            (r.syntax, r.value) == (record.syntax, record.value)
            for r in _records(blocks(shown, limit))
        )
    ):
        return ()
    indices = tuple(range(record.start, record.end + 1))
    return indices if Budget(page, limit).add(*indices) else ()
