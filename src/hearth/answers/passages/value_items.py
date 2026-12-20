"""A list's items keep their date, time and price lines with their names.

Event lists write each item as short lines: a day, a date, a photo, the name, a time, a
price. Ranked line by line, the lines that repeat a question's nouns won and the value
lines were skipped in every item: msg.com's concert calendar showed "December 2026" and
filter labels and skipped every date and time, theticketers.com kept "Doja Cat" and
"Ryan Castro" and skipped their times, and broadway.com's schedule kept each date and
dropped each "from $544.00" (2026-11-26). When a question asks for a price, a time or a
date, the page's main list is read as items, each one compact record of its lines, and
the items the question names come first, else the first items, with a count of the rest.
"""

import re
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from itertools import pairwise

from hearth.answers.passages.blocks import Block
from hearth.engine.content import word_count
from hearth.text.match_text import compatible

_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?"
_WEEKDAY = r"(?:mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun)(?:day|nesday|rsday|urday)?\.?"
_ASKS = {
    "price": re.compile(r"\b(?:prices?|costs?|fees?|from|tickets?|admission|cheapest)\b|\$", re.I),
    "time": re.compile(r"\b(?:times?|doors|starts?|kick-?off|showtimes?|hours)\b", re.I),
    "date": re.compile(
        rf"\b(?:dates?|when|schedule|{_MONTH}|{_WEEKDAY})(?![\w-])|\b\d{{1,2}}[/-]\d{{1,2}}\b",
        re.I,
    ),
}
_VALUES = {
    "price": re.compile(r"[$€£]\s?\d|\bfree\b", re.I),
    "time": re.compile(r"\b\d{1,2}(?::\d{2})?\s*(?:am|pm|a\.m\.|p\.m\.)|\b\d{1,2}:\d{2}\b", re.I),
    "date": re.compile(
        rf"^{_WEEKDAY}(?![\w-])|\b{_MONTH} \d{{1,2}}\b|\b\d{{1,2}} {_MONTH}"
        r"|\b\d{1,2}/\d{1,2}\b",
        re.I,
    ),
}
_WEEKDAY_WORD = re.compile(_WEEKDAY.removesuffix(r"\.?"))
_DIVIDER = re.compile(rf"(?:{_MONTH}) (?:19|20)\d{{2}}", re.I)
_IMAGE = re.compile(r"^!?\[\[?Image:|^!\[")
_LINK = re.compile(r"\[([^\[\]]*)\]\(([^()\s]*)\)")
_GLUED = re.compile(r"\]\(https?://[^()\s]*\)(?=\[)")
_WORD = re.compile(r"[^\W_]+")
_TARGET = re.compile(r"\]\([^\s]*?\)(?=$|\s|\[|\])")
_LINE_CHARS = 200
_MIN_ITEMS = 3
_MAX_ITEM_LINES = 14
_SHARE = 0.6
_STOP = frozenset(
    ("the", "a", "an", "of", "and", "or", "in", "on", "at", "for", "to", "by", "with", "vs")
)


@dataclass(frozen=True, slots=True)
class _Line:
    text: str
    block: int


def asked_kinds(query: str) -> frozenset[str]:
    return frozenset(kind for kind, pattern in _ASKS.items() if pattern.search(query))


def _kinds(text: str) -> frozenset[str]:
    plain = compatible(_LINK.sub(r"\1", text))
    return frozenset(kind for kind, pattern in _VALUES.items() if pattern.search(plain))


_SHAPES: tuple[tuple[str, Callable[[str, str], bool]], ...] = (
    ("image", lambda text, first: bool(_IMAGE.match(text))),
    # A link whose label runs over several lines.
    ("open", lambda text, first: text.startswith("[") and text.rfind("](") < text.rfind("[")),
    ("link", lambda text, first: bool(_LINK.fullmatch(text))),
    ("weekday", lambda text, first: bool(_WEEKDAY_WORD.fullmatch(first))),
    ("month", lambda text, first: first[:3] in _MONTHS),
    ("time", lambda text, first: bool(_VALUES["time"].match(text))),
    ("number", lambda text, first: first.isdecimal()),
)


def _signature(text: str) -> str:
    """The shape of a line, so the line that starts each item can be told apart."""
    first: str = next(iter(_WORD.findall(text.lower())), "")
    if text.startswith("**") and not _IMAGE.match(text):
        return "bold:" + first
    for name, test in _SHAPES:
        if test(text, first):
            return name
    return "text"


def _lines(page: Sequence[Block], start: int, end: int) -> list[_Line]:
    lines: list[_Line] = []
    for i in range(start, end):
        text = page[i].text.strip()
        # "from $544.00](https://...)[Hamilton": one item's last line and the next's first.
        # Only a label left open after the cut starts an item: "[A](x)[B](y)" stays one line.
        glued = (m.end() for m in _GLUED.finditer(text))
        cuts = [0, *(c for c in glued if "](" not in text[c:]), len(text)]
        parts = (text[a:b].strip() for a, b in pairwise(cuts))
        lines.extend(_Line(part, i) for part in parts if part)
    return lines


def _short(block: Block) -> bool:
    text = block.text.strip()
    shown = _TARGET.sub("]", text)
    return block.kind == "prose" and bool(text) and len(shown) <= _LINE_CHARS


def _runs(page: Sequence[Block]) -> list[tuple[str, int, int]]:
    """Runs of short lines in one section, cut at month dividers ("December 2026")."""
    runs: list[tuple[str, int, int]] = []
    label, start = "", 0
    for i in range(len(page) + 1):
        divider = i < len(page) and _DIVIDER.fullmatch(page[i].text.strip())
        ends = (
            i == len(page)
            or not _short(page[i])
            or divider
            or (i > start and page[i].path != page[start].path)
        )
        if ends:
            if i - start >= _MIN_ITEMS * 2:
                runs.append((label, start, i))
            label = page[i].text.strip() if divider else ""
            start = i + 1 if divider or (i < len(page) and not _short(page[i])) else i
    return runs


def _items(lines: list[_Line]) -> list[list[_Line]]:
    """Split a run at its starter: the line shape that opens the run and recurs."""
    shapes = [_signature(line.text) for line in lines]
    counts = Counter(shapes)
    for first in range(min(3, len(lines))):
        shape = shapes[first]
        if counts[shape] < _MIN_ITEMS:
            continue
        starts = [i for i in range(first, len(lines)) if shapes[i] == shape]
        gaps = [b - a for a, b in pairwise(starts)]
        if gaps and min(gaps) >= 2 and max(gaps) <= _MAX_ITEM_LINES:
            ends = [*starts[1:], min(len(lines), starts[-1] + max(gaps))]
            return [lines[a:b] for a, b in zip(starts, ends, strict=True)]
    return []


def _one_link(item: list[_Line]) -> bool:
    """An item names one page: one line with a link besides its photo.

    A week of opening hours has none, and a meeting calendar's rows link a statement, a
    press conference and minutes: cut where they repeat, such rows lose their month.
    """
    return sum("](" in line.text and not _IMAGE.match(line.text) for line in item) == 1


def _record(item: list[_Line]) -> str:
    """The item's lines joined by middle dots, photos left out, one link kept."""
    shown = [line.text for line in item if not _IMAGE.match(line.text)]
    text = " · ".join(shown)
    links = list(_LINK.finditer(text))
    if len(links) > 1:
        # Buttons ("GAME CENTER") keep their labels; the item keeps its own link.
        keep = links[0]
        text = _LINK.sub(lambda m: m[0] if m.start() == keep.start() else m[1], text)
    if text.startswith("[") and "](" not in text.split(" · ")[0]:
        # A label over several lines: one link around the joined label.
        label, _, target = text.rpartition("](")
        text = label + "](" + target
    return text


def _months(text: str) -> set[int]:
    text = compatible(text)
    found = {_MONTHS.index(m[:3].lower()) + 1 for m in re.findall(_MONTH, text, re.I)}
    found |= {int(m) for m in re.findall(r"\b(\d{1,2})/\d{1,2}\b", text) if 1 <= int(m) <= 12}
    return found


def _days(text: str) -> set[tuple[int, int]]:
    """Month and day of each date written as "Dec 5", "5 December", "12/05" or "12-05-2026"."""
    text = compatible(text)
    found = {
        (_MONTHS.index(m[:3].lower()) + 1, int(d))
        for m, d in re.findall(rf"\b({_MONTH}) (\d{{1,2}})\b", text, re.I)
    }
    found |= {
        (_MONTHS.index(m[:3].lower()) + 1, int(d))
        for d, m in re.findall(rf"\b(\d{{1,2}}) ({_MONTH})", text, re.I)
    }
    found |= {(int(m), int(d)) for m, d in re.findall(r"\b(\d{1,2})[/-](\d{1,2})\b", text)}
    return {(m, d) for m, d in found if 1 <= m <= 12 and 1 <= d <= 31}


def _named(item: str, words: frozenset[str], months: set[int], days: set[tuple[int, int]]) -> int:
    plain = set(_WORD.findall(compatible(_LINK.sub(r"\1", item)).lower()))
    shown = _LINK.sub(r"\1", item)
    # A day the question names outweighs its month, and both outweigh shared words.
    return (
        len(words & plain)
        + (2 if months and months & _months(shown) else 0)
        + (4 if days and days & _days(shown) else 0)
    )


def value_items(
    page: tuple[Block, ...], query: str, limit: int
) -> tuple[tuple[Block, ...], tuple[tuple[int, ...], ...]]:
    """The page with its lists' items as records, and the records to keep."""
    if not asked_kinds(query):
        return page, ()
    months = _months(query)
    lists = []
    for label, start, end in _runs(page):
        found = _items(_lines(page, start, end))
        valued = sum(bool(_kinds(" ".join(line.text for line in item))) for item in found)
        named = sum(_one_link(item) for item in found)
        if len(found) >= _MIN_ITEMS and 2 * valued >= len(found) and 5 * named >= 4 * len(found):
            # A list under the month the question names first, then the longest.
            lists.append(((bool(months & _months(label)), len(found)), found))
    if not lists:
        return page, ()
    lists.sort(key=lambda entry: entry[0], reverse=True)
    return _keep(page, [item for _, found in lists for item in found], query, limit, months)


def _keep(
    page: tuple[Block, ...],
    found: list[list[_Line]],
    query: str,
    limit: int,
    months: set[int],
) -> tuple[tuple[Block, ...], tuple[tuple[int, ...], ...]]:
    words = frozenset(w for w in _WORD.findall(query.lower()) if w not in _STOP and len(w) > 2)
    words -= {w for w in words if any(p.fullmatch(w) for p in _ASKS.values())}
    records = [_record(item) for item in found]
    days = _days(query)
    scores = [_named(record, words, months, days) for record in records]
    # The items the question names come first, the most named first; without any, the
    # first items. Items named by much less than the best (only the year) are not named.
    floor = max(1.0, max(scores, default=0) / 2)
    named = sorted((i for i, s in enumerate(scores) if s >= floor), key=lambda i: (-scores[i], i))
    order = named or list(range(len(records)))
    room, keep = int(limit * _SHARE), []
    for i in order:
        if len(records[i]) + 2 > room:
            break
        keep.append(i)
        room -= len(records[i]) + 2
    if not keep:
        return page, ()
    first = {item[0].block: n for n, item in enumerate(found)}
    covered = {line.block for item in found for line in item}
    blocks: list[Block] = []
    groups: list[tuple[int, ...]] = []
    for i, block in enumerate(page):
        if i in first:
            n = first[i]
            last = page[found[n][-1].block]
            record = records[n]
            blocks.append(
                replace(
                    block,
                    text=record,
                    source=record,
                    words=word_count(record),
                    source_end_word=last.word_start + last.words,
                    omitted_records=(len(records) - len(keep)) if n == max(keep) else 0,
                )
            )
            if n in keep:
                groups.append((len(blocks) - 1,))
        elif i not in covered:
            blocks.append(block)
    return tuple(blocks), tuple(groups)
