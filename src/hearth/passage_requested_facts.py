"""Keep the requested values with their labels on pages of examples and records."""

import re
from bisect import bisect_left
from calendar import month_abbr, month_name
from collections import Counter
from collections.abc import Iterator
from itertools import groupby

from hearth.passage_blocks import Block
from hearth.passage_budget import Budget
from hearth.passage_definitions import definitions
from hearth.passage_literal import text_read
from hearth.passage_table_headers import cells
from hearth.passage_units import printed_paragraph
from hearth.search.words import tokens

type Group = tuple[int, ...]
_VERSION = re.compile(r"\bv?(\d+(?:\.\d+)+)\b", re.I)
_ITEM = re.compile(r"^\s*-\s+\*\*([^*\n]+)\*\*\s*\(")
_TIME = re.compile(r"\b(?:1[0-2]|0?[1-9]):[0-5]\d\s*[ap]m", re.I)
_MONEY = re.compile(r"[$€£¥]\s?\d")
_NUMBERED = re.compile(r"\b(?:figure|fig\.|exhibit)\s+\d+\b", re.I)
_UNIT = re.compile(r"\b\d+(?:\.\d+)?\s+([a-z]+)\b", re.I)
_MONTH = re.compile(r"\b(?:" + "|".join((*month_name[1:], *month_abbr[1:])) + r")\b", re.I)


def whole_release(page: tuple[Block, ...], query: str) -> bool:
    """A version overview can name multiple categories of the release's own notes."""
    versions = _VERSION.findall(query)
    if not versions:
        return False
    scopes: dict[tuple[int, ...], set[str]] = {}
    owned = 0
    for b in page:
        if not b.path or not (title := _VERSION.fullmatch(b.path[0].title)):
            continue
        if not any((title[1] + ".").startswith(v + ".") for v in versions):
            continue
        owned += 1
        for depth, h in enumerate(b.path[1:], 1):
            key = tuple(parent.number for parent in b.path[:depth])
            scopes.setdefault(key, set()).add(h.title)
    if owned * 2 <= len(page):
        return False
    asked = set(tokens(query)) - set(versions)
    # Two independently named sibling categories ("breaking changes", "deprecations")
    # request the notes across the release. A single category still gets passages.
    for titles in scopes.values():
        hits = [words for title in titles if (words := asked.intersection(tokens(title)))]
        counts = Counter(word for words in hits for word in words)
        named = [words for words in hits if any(counts[w] == 1 for w in words)]
        if len(named) >= 2 and any(len(words) >= 2 for words in named):
            return True
    return False


def _labelled(page: tuple[Block, ...], query: str) -> Iterator[Group]:
    # An exact multiword glossary term, whether asked alone or in a sentence.
    folded = query.casefold()
    for name, start, end in definitions(page):
        if name.casefold() not in folded:
            continue
        if len(tokens(name)) >= 2 and re.search(rf"(?<!\w){re.escape(name)}(?!\w)", query, re.I):
            yield tuple(range(start, min(end, start + 2)))
    for i, block in enumerate(page):
        label = _ITEM.match(block.text)
        if not label or label[1].casefold() not in folded:
            continue
        if not re.search(rf"(?<!\w){re.escape(label[1])}(?!\w)", query, re.I):
            continue
        example = re.compile(rf"(?<!\w){re.escape(label[1])}\s*=")
        # Only an actual use corroborates the parameter label. The list item
        # explains the setting and the worked example shows the spelling.
        for j, code in enumerate(page):
            if code.kind == "code" and example.search(code.text):
                yield (i,)
                if j and page[j - 1].path == code.path and page[j - 1].text.endswith(":"):
                    yield (j - 1, j)
                else:
                    yield (j,)
                break


def _dated_items(page: tuple[Block, ...], query: str) -> Iterator[Group]:
    months = {m[:3].casefold() for m in _MONTH.findall(query)}
    if len(months) < 2:
        return
    asked = set(tokens(query))
    winners: dict[str, tuple[int, Group]] = {}
    for i in range(2, len(page)):
        b = page[i]
        if not b.text.startswith("  ") or not page[i - 1].text.lstrip().startswith("["):
            continue
        matched = _MONTH.match(b.text.strip())
        if not matched or (month := matched[0][:3].lower()) not in months:
            continue
        score = len(asked.intersection(tokens(text_read(b.text))))
        if month not in winners or score > winners[month][0]:
            group = (i - 2, i - 1, i) if page[i - 2].text.startswith("- ") else (i - 1, i)
            winners[month] = score, group
    yield from (pair[1] for pair in winners.values())


def _minutes(time: str) -> int:
    value = time.replace(" ", "").lower()
    hour, minute = value[:-2].split(":")
    return int(hour) % 12 * 60 + (720 if value.endswith("pm") else 0) + int(minute)


def _named_times(page: tuple[Block, ...], asked: set[int]) -> Iterator[Group]:
    slots: dict[int, list[int]] = {}
    for i, b in enumerate(page):
        label = text_read(b.text).lstrip(" *-[")
        if time := _TIME.match(label):
            slots.setdefault(_minutes(time[0]), []).append(i)
    available = sorted(slots)
    for target in sorted(asked):
        if target in slots:
            matches = [target]
        else:
            # An unavailable departure can be bracketed by the previous and next
            # service. Do not return a day's timetable for one missing time.
            at = bisect_left(available, target)
            matches = available[max(0, at - 1) : at + 1]
        for nearest in matches:
            yield from ((i,) for i in slots[nearest])


def _value_lines(page: tuple[Block, ...], query: str) -> Iterator[Group]:
    times = {_minutes(time) for time in _TIME.findall(query)}
    if times:
        yield from _named_times(page, times)
        return
    slots = bool(
        re.search(r"\b(?:available|wait)\b.*\btime\b|\btime\b.*\bavailable\b", query, re.I)
    )
    prices = bool(re.search(r"\b(?:price|rent|cost)s?\b", query, re.I))
    if not slots and not prices:
        return
    # A schedule can put the time in a link label. Compare the displayed value only.
    for _, items in groupby(enumerate(page), key=lambda p: p[1].path):
        run: list[int] = []
        for i, b in items:
            label = text_read(b.text).lstrip(" *-[")
            priced = (
                prices and b.text.startswith("  ") and len(label) < 100 and _MONEY.search(label)
            )
            if priced or (slots and _TIME.match(label)):
                run.append(i)
            else:
                if len(run) > 1:
                    yield tuple(run)
                run = []
        if len(run) > 1:
            yield tuple(run)


def _tables(page: tuple[Block, ...], query: str) -> Iterator[Group]:
    """A requested measure can be the table's header, a row label or the unit of its values."""
    asked = set(tokens(query))
    compare = bool(asked & {"highest", "lowest", "maximum", "minimum"})
    symbols = set(re.findall(r"\b[A-Z]{2,6}\b", query))
    for i, b in enumerate(page):
        if b.kind != "table":
            continue
        head, _, body = b.text.partition("\n")
        columns = set(tokens(text_read(head)))
        if compare and len(asked & columns) >= 2:
            yield (i,)
            continue
        # Comparing several named series: quote a table only if it supplies a measure
        # the query names as well as those subjects (on the header or row axis).
        if len(symbols) >= 2:
            rows = [
                text_read(cells(line)[0]).strip("[]") for line in body.splitlines() if cells(line)
            ]
            heads = {text_read(cell).strip("[]") for cell in cells(head)}
            if len(symbols.intersection(heads | set(rows))) >= 2:
                measures = asked - {s.lower() for s in symbols}
                if measures & (columns | set(tokens(" ".join(rows)))):
                    yield (i,)
                continue
        if b.path and asked.intersection(tokens(b.path[-1].title)):
            # A request in days, minutes, etc. needs a row with the stated duration.
            units = {m.casefold() for m in _UNIT.findall(text_read(body))}
            if units & asked & {"days", "hours", "minutes", "weeks", "months"}:
                yield (i,)


def _figure(page: tuple[Block, ...], query: str, limit: int) -> Iterator[Group]:
    if not (ref := _NUMBERED.search(query)):
        return
    for i, b in enumerate(page):
        # The caption identifies the figure; the printed paragraph opening with
        # its number explains its measurements, even across floating captions.
        if re.match(re.escape(ref[0]) + r"\s+[a-z]", b.text, re.I) and (
            paragraph := printed_paragraph(page, i, limit)
        ):
            yield paragraph.indices


def requested_facts(page: tuple[Block, ...], query: str, limit: int) -> tuple[Group, ...]:
    groups = dict.fromkeys(
        (
            *_labelled(page, query),
            *_dated_items(page, query),
            *_tables(page, query),
            *_value_lines(page, query),
            *_figure(page, query, limit),
        )
    )
    # The fields supplement the passage. Leave room for the explanation and never
    # reserve an entire long catalog just because one of its columns was requested.
    budget = Budget(page, min(limit * 2 // 3, 6_000))
    return tuple(group for group in groups if budget.add(*group))
