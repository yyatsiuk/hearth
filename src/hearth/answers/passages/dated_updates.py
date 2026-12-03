"""A current-state question reads date-led updates with the state printed above them."""

import re
from bisect import bisect_left
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from datetime import date
from itertools import pairwise

from hearth.answers.passages.blocks import Block, assemble, prefix
from hearth.answers.passages.budget import Budget
from hearth.answers.passages.excerpt import Selection
from hearth.answers.passages.row_dates import (
    Key,
    asks_for_history,
    cell_date,
    latest_words,
    names_period,
)
from hearth.answers.passages.sentences import prose_parts
from hearth.engine.content import word_count
from hearth.search.words import tokens
from hearth.text.period_text import MONTH, YEAR

# Require a day (not a fiscal year, month label, release number or table of prices).
_DATE = rf"{YEAR}-\d{{1,2}}-\d{{1,2}}|\d{{1,2}}/\d{{1,2}}/{YEAR}"
_NAMED = rf"(?:{MONTH}\s+\d{{1,2}}|\d{{1,2}}\s+{MONTH})(?:,?\s+{YEAR})?"
_STAMP = re.compile(
    rf"^(?:[-+*]\s+)?[*_]*(?P<day>{_DATE}|{_NAMED})(?!\d)"
    r"(?:[ T](?P<hour>\d{1,2}):(?P<min>\d{2})(?::(?P<sec>\d{2}))?"
    r"(?:\s*(?P<ampm>[ap]m)\b)?"
    r"(?P<zone>\s*(?:[+-]\d{2}:?\d{2}|Z)\b|\s+(?-i:[A-Z]{2,5})\b)?)?"
    r"(?=[\s*_:,\u2013\u2014-]|$)",
    re.I,
)
_STATE_WORDS = {
    "open", "events", "event", "incident", "incidents", "state", "status", "updates", "update",
    "today", "now", "which", "any", "right", "there", "happening",
}  # fmt: skip
# A current-state read shows the last change and two preceding updates per incident.
_CURRENT_ENTRIES = 3
# RFC 5322's North American named offsets; every other abbreviation can only
# be compared to itself. A numeric offset is unambiguous across midnight, too.
_ZONE_HOURS = {
    "UT": 0,
    "UTC": 0,
    "Z": 0,
    "GMT": 0,
    "EDT": -4,
    "EST": -5,
    "CDT": -5,
    "CST": -6,
    "MDT": -6,
    "MST": -7,
    "PDT": -7,
    "PST": -8,
}


@dataclass(frozen=True, slots=True)
class _Stamp:
    day: Key
    seconds: int
    basis: str  # UTC when normalized; otherwise the printed zone or no zone.

    def instant(self) -> int:
        year, month, day = self.day
        ordinal = (
            date(year, month, day).toordinal()
            if year > 0
            else (date(2000, month, day).toordinal() + year * 366)
        )
        return ordinal * 86400 + self.seconds


def _zone(raw: str) -> tuple[str, int] | None:
    if raw in _ZONE_HOURS:
        return "UTC", 3600 * _ZONE_HOURS[raw]
    if not raw.startswith(("+", "-")):
        return raw, 0
    digits = raw[1:].replace(":", "")
    hours, minutes = int(digits[:2]), int(digits[2:])
    if hours > 14 or minutes > 59 or (hours == 14 and minutes):
        return None
    return "UTC", (3600 * hours + 60 * minutes) * (-1 if raw.startswith("-") else 1)


def _stamp(block: Block) -> _Stamp | None:
    if block.kind != "prose" or block.source_word or not (m := _STAMP.match(block.text)):
        return None
    day = m["day"]
    key = cell_date(day)
    if not key:
        # A yearless day has only month/day precision. Use a leap year for validation,
        # not as its year, so February 29 is accepted without guessing today's year.
        if re.search(YEAR, day) or not (key := cell_date(day + " 2000")):
            return None
        key = (0, key[1], key[2])
    hour, minute, second = (int(m[name] or 0) for name in ("hour", "min", "sec"))
    if m["ampm"]:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + 12 * (m["ampm"].lower() == "pm")
    body = block.source[m.end() :]
    if hour > 23 or minute > 59 or second > 59 or not any(c.isalpha() for c in body):
        return None
    zone = _zone((m["zone"] or "").strip().upper())
    if zone is None or re.match(r"\s*(?:[+-]\d|\d{1,2}:)", block.text[m.end() :]):
        return None
    basis, offset = zone
    return _Stamp(key, hour * 3600 + minute * 60 + second - offset, basis)


@dataclass(frozen=True, slots=True)
class _Entry:
    stamp: _Stamp
    start: int
    end: int


def _runs(page: Sequence[Block]) -> Iterator[tuple[list[_Entry], tuple[int, ...]]]:
    i = 0
    while i < len(page):
        start = i
        entries = []
        while i < len(page) and page[i].path == page[start].path and (stamp := _stamp(page[i])):
            end = i + 1
            # A long dated paragraph was divided for the scorer. All its pieces
            # still belong to the entry that opened it.
            while end < len(page) and page[end].source_word:
                end += 1
            entries.append(_Entry(stamp, i, end))
            i = end
        if len(entries) >= 2:
            before = start
            # Short contiguous paragraphs in this very section are the state summary.
            while before and page[before - 1].path == page[start].path:
                block = page[before - 1]
                if block.kind != "prose" or block.words > 32 or block.source_word or _stamp(block):
                    break
                before -= 1
            yield entries, tuple(range(before, start))
        i = max(i, start + 1)


def update_words(query: str) -> tuple[str, ...]:
    if names_period(query) or asks_for_history(query):
        return ()
    return latest_words(query) or tuple(
        m[0].casefold() for m in re.finditer(r"\b(?:today|right now)\b", query, re.I)
    )


def _calendar(run: list[_Entry]) -> list[_Entry]:
    # Use the nearer calendar cycle for adjacent yearless months (a log may
    # jump straight from November to January). Only relative years are known.
    if any(e.stamp.day[0] for e in run):
        return run
    years = [0]
    for left, right in pairwise(run):
        delta = right.stamp.day[1] - left.stamp.day[1]
        years.append(years[-1] + (delta < -6) - (delta > 6))
    anchor = max(years)
    return [
        replace(e, stamp=replace(e.stamp, day=(y - anchor, *e.stamp.day[1:])))
        for e, y in zip(run, years, strict=True)
    ]


def _first_piece(
    page: Sequence[Block], start: int, lead: tuple[int, ...], limit: int
) -> tuple[Block, ...]:
    block = page[start]
    for indices in (lead, ()):
        state = tuple(page[i] for i in indices)
        room = limit - len(assemble(state)[0]) - len(prefix(state[-1] if state else None, block))
        if room <= 0:
            continue
        _, part = next(prose_parts(block.text, room))
        # A timestamp alone cannot report what happened.
        if (
            len(part) <= room
            and (m := _STAMP.match(part))
            and re.search(r"[^\W\d_]", part[m.end() :])
        ):
            return (*state, replace(block, text=part, words=word_count(part)))
    return ()


def _matching_runs(
    page: Sequence[Block], query: str, cues: tuple[str, ...]
) -> Iterator[tuple[list[_Entry], tuple[int, ...]]]:
    subject = set(tokens(query)) - set(tokens(" ".join(cues))) - _STATE_WORDS
    for run, lead in _runs(page):
        start = run[0].start
        if subject:
            # A bridge maintenance log does not answer a current bridge toll question.
            topic = " ".join(h.title for h in page[start].path)
            text = " ".join(b.text for b in page[lead[0] if lead else start : run[-1].end])
            if not subject.issubset(tokens(topic + " " + text)):
                continue
        # Relative dates or an unrecognized zone can still be ordered within a run.
        if len({(bool(e.stamp.day[0]), e.stamp.basis) for e in run}) == 1:
            yield run, lead


@dataclass(frozen=True, slots=True)
class _UpdateSpan:
    first_word: int
    end_word: int
    newest: bool


@dataclass(frozen=True, slots=True)
class UpdatePick:
    blocks: tuple[Block, ...]
    spans: tuple[_UpdateSpan, ...]  # all matching entries, in source order

    def describe(self, chosen: Selection, limit: int) -> Selection:
        """Count authored entries after packing and deduplication, not their split blocks."""
        # If every selected passage was already quoted, the earlier-source reference
        # accounts for those entries. Keep the cap on the rest of the log.
        starts = [b.word_start for b in chosen.visible or self.blocks]
        missing = [
            s
            for s in self.spans
            if (i := bisect_left(starts, s.first_word)) == len(starts) or starts[i] >= s.end_word
        ]
        if not missing:
            return chosen
        count = len(missing)
        label = "update" if any(s.newest for s in missing) else "older update"
        note = f"{count:,} {label}{'s' if count != 1 else ''} omitted."
        chosen = replace(chosen, excerpt=replace(chosen.excerpt, update_omission=note))
        if not chosen.visible:
            return chosen
        first, last = chosen.visible[0], chosen.visible[-1]
        # assemble() already marks interior gaps. Only the open edges need markers.
        before = first.word_start - self.spans[0].first_word
        after = self.spans[-1].end_word - last.word_start - last.words
        lead = f"[… {before:,} words skipped …]" if before > 0 else ""
        tail = f"[… {after:,} words skipped …]" if after > 0 else ""
        text = chosen.excerpt.text
        if lead:
            header = prefix(None, first)
            text = f"{header}{lead}\n\n{text[len(header) :]}"
        if tail:
            text += "\n\n" + tail
        if len(text) > limit:
            # A tiny limit may fit the answer or an edge marker alone. Keep the answer
            # inside the budget and print the markers immediately outside its delimiters.
            chosen = replace(chosen, outside_gaps=(lead, tail))
            text = chosen.excerpt.text
        return replace(chosen, excerpt=replace(chosen.excerpt, text=text))


def dated_updates(
    page: Sequence[Block], query: str, cues: tuple[str, ...], limit: int
) -> UpdatePick | None:
    """Fund one update per run before its second or third, then display in page order."""
    runs = list(_matching_runs(page, query, cues))
    calendars = {(bool(run[0].stamp.day[0]), run[0].stamp.basis) for run, _ in runs}
    options = []
    spans = []
    for index, (run, _lead) in enumerate(runs):
        recent = sorted(_calendar(run), key=lambda e: e.stamp.instant(), reverse=True)[
            :_CURRENT_ENTRIES
        ]
        for e in run:
            last = page[e.end - 1]
            spans.append(
                _UpdateSpan(
                    page[e.start].word_start,
                    last.word_start + last.words,
                    e.start == recent[0].start,
                )
            )
        for depth, e in enumerate(recent):
            # When two logs use different calendars, fund each turn in page order.
            time = -e.stamp.instant() if len(calendars) == 1 else 0
            options.append((depth, time, index, e))
    budget = Budget(tuple(page), limit)
    closed: set[int] = set()
    partial: tuple[Block, ...] = ()
    for depth, _, index, entry in sorted(options, key=lambda item: item[:3]):
        if index in closed:
            continue
        state = runs[index][1] if depth == 0 else ()
        if not budget.add(*state, entry.start):
            if not budget.chosen:
                partial = _first_piece(page, entry.start, state, limit)
                if partial:
                    break
            closed.add(index)
            continue
        for i in range(entry.start + 1, entry.end):
            if not budget.add(i):
                closed.add(index)
                break
    visible = partial or tuple(page[i] for i in budget.chosen)
    return UpdatePick(visible, tuple(spans)) if visible else None
