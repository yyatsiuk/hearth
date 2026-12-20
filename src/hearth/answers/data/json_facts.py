"""What a JSON answer says beside its records: totals with their qualifiers, paging, other lists."""

import re
from collections.abc import Sequence
from dataclasses import dataclass

from hearth.answers.data.json_cells import cut, dotted, scalar_text
from hearth.answers.data.json_records import (
    COUNT_KEYS,
    PAGING_KEYS,
    envelope,
    is_records,
    named_as,
    opens,
)
from hearth.structured.dates import key_words
from hearth.structured.tree import Data, Path

_CONTROL_CHARS = 300  # a cursor is useless when cut; longer ones are named by path
# A word in a field's name that says its number is not the exact total: Elasticsearch's
# `relation: gte`, Algolia's `exhaustiveNbHits: false`, Meilisearch's `estimatedTotalHits`.
_HEDGES = {"approx", "approximate", "approximately", "est", "estimate", "estimated", "estimation"}
_QUALIFIERS = {
    *_HEDGES,
    "accuracy",
    "accurate",
    "bound",
    "exact",
    "exhaustive",
    "lower",
    "relation",
    "upper",
}
_AT_LEAST = {"gt", "gte", "ge", ">", ">=", "atleast", "lowerbound", "min", "minimum"}
_AT_MOST = {"lt", "lte", "le", "<", "<=", "atmost", "upperbound", "max", "maximum"}
_TRUE = {"true", "yes", "1"}
_FALSE = {"false", "no", "0"}
_NEXT_FLAGS = {"hasmore", "hasnext", "hasnextpage"}


@dataclass(frozen=True, slots=True)
class OtherList:
    """A list in the answer outside the records: its path and what it holds."""

    path: Path
    items: list[Data]

    @property
    def records(self) -> bool:
        return is_records(self.items)

    @property
    def size(self) -> str:
        count = len(self.items)
        if not count:
            return "empty"
        kind = (
            "record"
            if self.records
            else "value"
            if all(not isinstance(item, (dict, list)) for item in self.items)
            else "item"
        )
        return f"{count:,} {kind}{'s' if count != 1 else ''}"


@dataclass(frozen=True, slots=True)
class Facts:
    source: str = ""  # the source's own numbers, each with the qualifier it came with
    paging: str = ""
    others: tuple[str, ...] = ()  # other fields beside the records, by path
    lists: tuple[OtherList, ...] = ()  # other lists beside the records


@dataclass(frozen=True, slots=True)
class _Count:
    label: str
    number: int
    reading: str  # "at least", "at most", "about" or ""
    qualifiers: tuple[tuple[str, str], ...]


def _relation(token: str) -> str:
    if token in _AT_LEAST:
        return "at least"
    if token in _AT_MOST:
        return "at most"
    return "about" if "approx" in token or "estimat" in token else ""


def _reading(key: str, text: str) -> str:
    """What a qualifier field says about the number it sits beside, or "" if it says nothing."""
    words = set(key_words(key))
    token = re.sub(r"[\s_-]", "", text.casefold())
    if words & {"relation", "accuracy"}:
        return _relation(token)
    if token in _TRUE:
        bound = "at least" if words & {"lower", "bound"} else "at most" if words & {"upper"} else ""
        return bound or ("about" if words & _HEDGES else "")
    # "exact" and "exhaustive" are flags too: false means the number is not the exact total.
    return "about" if token in _FALSE and words & {"accurate", "exact", "exhaustive"} else ""


def _count_key(path: Path) -> tuple[bool, bool]:
    """Whether the number at `path` is named as a count, and whether its name hedges."""
    key = path[-2] if len(path) > 1 and path[-1] == "value" else path[-1]
    if not isinstance(key, str):
        return False, False
    words = key_words(key)
    return "".join(w for w in words if w not in _HEDGES) in COUNT_KEYS, bool(set(words) & _HEDGES)


def _owns(qualifier: str, count: str, counts: list[str]) -> bool:
    """`total_relation` qualifies `total` and not `count`; a bare `relation` qualifies both."""
    words, mine = key_words(qualifier), key_words(count)
    if mine and words[: len(mine)] == mine:
        return True
    return not any(
        (name := key_words(other)) and words[: len(name)] == name
        for other in counts
        if other != count
    )


def _counts(scalars: dict[Path, str]) -> tuple[list[_Count], set[Path]]:
    """The source's own numbers with the qualifier fields beside each, and the paths used."""
    numbers = {
        path: text for path, text in scalars.items() if text.isdecimal() and _count_key(path)[0]
    }
    used: set[Path] = set()
    counts: list[_Count] = []
    for path, text in numbers.items():
        keys = [str(p[-1]) for p in numbers if p[:-1] == path[:-1]]
        owned = [
            (p, str(p[-1]), t)
            for p, t in scalars.items()
            if p[:-1] == path[:-1]
            and p not in numbers
            and isinstance(p[-1], str)
            and set(key_words(p[-1])) & _QUALIFIERS
            and _owns(p[-1], str(path[-1]), keys)
        ]
        readings = [reading for _, key, t in owned if (reading := _reading(key, t))]
        hedged = "about" if _count_key(path)[1] else ""
        used.update([path, *(p for p, _, _ in owned)])
        counts.append(
            _Count(
                _label(path),
                int(text),
                next(iter(readings), hedged),
                tuple((key, t) for _, key, t in owned),
            )
        )
    return counts, used


def _render(count: _Count, note: str = "") -> str:
    inside = count.label + "".join(f"; {key} {text}" for key, text in count.qualifiers) + note
    return f"{count.reading + ' ' if count.reading else ''}{count.number:,} ({inside})"


def _next_page(scalars: dict[Path, str]) -> bool:
    for path, text in scalars.items():
        words = key_words(path[-1]) if isinstance(path[-1], str) else ()
        flat = "".join(words)
        if any(word.startswith("next") for word in words) and text.casefold() not in _FALSE:
            return True
        if flat in _NEXT_FLAGS and text.casefold() in _TRUE:
            return True
    return False


def _source(counts: list[_Count], shown: int | None, more: bool) -> str:
    """A total is "in all" only when one number is the one total and nothing hedges it.

    Several numbers (`count` and `total`) are named by path and none is called the total.
    A number equal to the records in the reply while the source offers a next page counts
    this response: Twitter's `result_count`.
    """
    if not counts:
        return ""
    if len(counts) == 1:
        (count,) = counts
        if more and shown and count.number == shown and not count.reading:
            return (
                f"The source reports {_render(count)}, equal to the records shown, and offers "
                "a next page: it is not given as the total."
            )
        return f"The source reports {_render(count)} in all."
    same = "; the same as the records shown"
    parts = [_render(c, same if shown and c.number == shown else "") for c in counts]
    return f"The source reports several counts: {', '.join(parts)}."


def facts(value: Data, records: Path, shown: int | None = None) -> Facts:
    """The source's totals and paging controls, the other fields and the other lists.

    `shown` is how many records the source returned under `records`.
    """
    scalars: dict[Path, str] = {}
    lists: list[OtherList] = []
    unopened: list[str] = []
    for path, child in envelope(value):
        if path[: len(records)] == records:
            continue
        if isinstance(child, list):
            lists.append(OtherList(path, child))
        elif isinstance(child, dict):
            if child and not opens(child, path):
                unopened.append(f"{_label(path)} ({len(child):,} fields)")
        elif child is not None and child != "":
            scalars[path] = scalar_text(child)
    counts, used = _counts(scalars)
    paging: list[str] = []
    others: list[str] = []
    for path, text in scalars.items():
        if path in used:
            continue
        label = _label(path)
        if named_as(path, PAGING_KEYS):
            long = len(text) > _CONTROL_CHARS
            paging.append(
                f"{label} {len(text):,} characters; query {dotted(path)} for it"
                if long
                else f"{label} {text}"
            )
        else:
            others.append(label)
    controls = f"Paging: {', '.join(paging)}." if paging else ""
    source = _source(counts, shown, _next_page(scalars))
    return Facts(source, controls, (*others, *unopened), tuple(lists))


def _label(path: Path) -> str:
    return dotted(path).removeprefix("$.").removeprefix("$")


def beside(others: tuple[str, ...], size: int = 240) -> str:
    """Names of the other fields beside the records, nested groups counted, within `size`."""
    groups: dict[str, int] = {}
    for name in others:
        parts = name.split(".")
        key = ".".join(parts[:2]) + ".*" if len(parts) > 2 else name
        groups[key] = groups.get(key, 0) + 1
    names = [f"{key} ({count})" if count > 1 else key for key, count in groups.items()]
    if not names:
        return ""
    kept: list[str] = []
    for name in names:
        if len("Beside the records: ") + len(", ".join([*kept, name])) + 12 > size:
            break
        kept.append(name)
    left = len(names) - len(kept)
    tail = f" (+{left:,} more)" if left else ""
    return cut("Beside the records: " + ", ".join(kept) + tail + ".", size)


def lists_note(lists: Sequence[OtherList], size: int = 300) -> str:
    """Each other list by path and length, within `size`: a list is never left unnamed."""
    if not lists:
        return ""
    names = [f"{dotted(other.path)} ({other.size})" for other in lists]
    kept: list[str] = []
    for name in names:
        if kept and len("Other lists: ") + len(", ".join([*kept, name])) + 14 > size:
            break
        kept.append(name)
    left = len(names) - len(kept)
    tail = f" (+{left:,} more)" if left else ""
    return "Other lists: " + ", ".join(kept) + tail + "."
