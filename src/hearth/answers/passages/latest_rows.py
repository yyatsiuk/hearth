"""The newest rows of a long dated table, or the row that holds a date the question names.

EIA's weekly gasoline page is one table, oldest row first from 1990, written one line per
month ("2026-Nov 11/02 4.153 11/09 3.995 11/16 3.805 11/23 3.642") and closed by
"Release Date: 11/24/2026". Asked "latest week regular gasoline price", the reply was the
page from its top: at 3,500 characters it held 1990, and a question naming "2026-Nov"
matched that month in every year (2026-11-30). A question asking for the latest value now
gets the rows with the newest dates, at whichever end the table keeps them, with the
page's own release lines; a question naming a full date the page prints in another form
gets the row holding it.

A dated table is at least twelve rows in one place (Markdown table rows, or consecutive
one-line paragraphs in one section) that each open with a date, in date order. A few
dates in prose are not one: they are not rows, and they are not twelve in a run.
"""

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from itertools import pairwise

from hearth.answers.passages.blocks import Block, assemble, is_list_item, table_rows
from hearth.answers.passages.dated_updates import UpdatePick, dated_updates, update_words
from hearth.answers.passages.row_dates import (
    Key,
    asked_date,
    asks_for_history,
    cell_date,
    latest_words,
    prints_day,
    row_date,
)
from hearth.answers.passages.table_headers import cells
from hearth.text.match_text import compatible

_MIN_ROWS = 12  # past a short table of twelve lines, which shows whole (passage_row_keys.py)
_NEWEST = 6  # rows shown for a latest value: the newest and a few before it to compare
_TABLE_SHARE = 0.75  # of a Markdown table's rows dated, so a total row does not stop it
_ROW_CHARS = 300  # a paragraph longer than this is prose, not a row
_LEAD_LINES = 3  # title and column lines directly above a run of rows
_LEAD_CHARS = 160
_RELEASE_LINES = 4
# The page's own lines saying when its data came out or comes next ("Release Date:
# 11/24/2026", "Next release: December 23, 2026", "Last updated: November 26, 2026").
_RELEASE = re.compile(
    r"^(?:(?:next|current|latest)\s+release(?:\s+date)?|release\s+date|released(?:\s+on)?"
    r"|(?:last\s+)?(?:updated|modified|revised)(?:\s+(?:on|date))?"
    r"|last\s+(?:update|modification|revision)|next\s+update)\s*[:\s]\s*\S.*\d",
    re.I,
)
_MARKUP = re.compile(r"^(?:[-+*]\s+)?[*_]*")
_WORD = re.compile(r"[^\W_]+")
_STOP = frozenset(
    ("a", "an", "the", "of", "for", "and", "or", "to", "in", "on", "by", "as", "at", "is",
     "are", "was", "what", "which", "how", "with", "from", "per", "s", "value", "most",
     "recent", "latest", "newest", "current", "currently", "last", "this")
)  # fmt: skip


@dataclass(frozen=True, slots=True)
class _Dated:
    rows: tuple[tuple[Block, Key], ...]  # in page order
    lead: tuple[Block, ...]  # title and column lines above the rows
    context: frozenset[str]  # words of the lead lines, headings and column labels
    ascending: bool


@dataclass(frozen=True, slots=True)
class Pick:
    blocks: tuple[Block, ...]
    note: str
    omitted: int  # dated rows not shown
    answered: frozenset[str]  # asked words the pick answers: "latest", a date as written
    updates: UpdatePick | None = None


def _words(text: str) -> frozenset[str]:
    words = (w.casefold() for w in _WORD.findall(compatible(text)))
    return frozenset(w[:-1] if len(w) > 3 and w.endswith("s") else w for w in words) - _STOP


def _ordered(keys: Sequence[Key]) -> bool | None:
    """True oldest first, False newest first, None when the keys are not in date order."""
    pairs = list(pairwise(keys))
    if keys[0] == keys[-1]:
        return None
    if all(a <= b for a, b in pairs):
        return True
    return False if all(a >= b for a, b in pairs) else None


def _one_line(block: Block, limit: int) -> str:
    text = block.text.strip()
    one = block.kind == "prose" and "\n" not in text and len(text) <= limit
    return text if one else ""


def _lead(page: Sequence[Block], i: int) -> tuple[Block, ...]:
    found: list[Block] = []
    for j in range(i - 1, max(-1, i - 1 - _LEAD_LINES), -1):
        text = _one_line(page[j], _LEAD_CHARS)
        if (
            not text
            or page[j].path != page[i].path
            or "](" in text
            or is_list_item(text)
            or text.endswith((".", "?", "!"))
            or row_date(text)
        ):
            break
        found.append(page[j])
    return tuple(reversed(found))


def _headings(block: Block) -> str:
    return " ".join(h.title for h in block.path if not h.table and not h.caption)


def _runs(page: Sequence[Block]) -> Iterator[_Dated]:
    """Consecutive one-line paragraphs in one section, each opening with a date."""
    i = 0
    while i < len(page):
        j = i
        rows: list[tuple[Block, Key]] = []
        while j < len(page) and page[j].path == page[i].path:
            key = row_date(text) if (text := _one_line(page[j], _ROW_CHARS)) else None
            if key is None:
                break
            rows.append((page[j], key))
            j += 1
        order = _ordered([key for _, key in rows]) if len(rows) >= _MIN_ROWS else None
        if order is not None:
            lead = _lead(page, i)
            context = " ".join((_headings(page[i]), *(b.text for b in lead)))
            yield _Dated(tuple(rows), lead, _words(context), order)
        i = max(j, i + 1)


def _tables(page: Sequence[Block]) -> Iterator[_Dated]:
    """Markdown tables whose rows open with a date in their first cell."""
    for i, block in enumerate(page):
        if block.kind != "table" or (block.path and block.path[-1].table):
            continue
        records = tuple(table_rows(block))
        rows = tuple((row, key) for row in records if (key := _row_cell_date(row)))
        if len(rows) < max(_MIN_ROWS, _TABLE_SHARE * len(records)):
            continue
        if (order := _ordered([key for _, key in rows])) is None:
            continue
        lead = _lead(page, i)
        header = records[0].path[-1].line if records else ""
        context = " ".join((_headings(block), header, *(b.text for b in lead)))
        yield _Dated(rows, lead, _words(context), order)


def _row_cell_date(row: Block) -> Key | None:
    first = cells(row.text.split("\n", 1)[0])
    return cell_date(first[0]) if any(first[1:]) else None


def _named(dated: _Dated, query: str, answered: frozenset[str]) -> bool:
    # The table is about what the question names: a changelog under "Date | Change" does
    # not answer "current return policy" by its newest entries.
    asked = _words(query) - answered
    return len(asked & dated.context) >= min(2, len(asked))


def _dated_table(page: Sequence[Block], query: str, answered: frozenset[str]) -> _Dated | None:
    # A dated prose log can also look like a table of short rows. A request for its
    # history bypasses both shortcuts. Actual price tables still answer latest-value queries.
    runs = iter(()) if asks_for_history(query) else _runs(page)
    found = [d for d in (*runs, *_tables(page)) if _named(d, query, answered)]
    if not found:
        return None
    asked = _words(query)
    return max(found, key=lambda d: (len(asked & d.context), len(d.rows)))


def _release_lines(page: Sequence[Block], dated: _Dated) -> tuple[Block, ...]:
    shown = {id(row) for row, _ in dated.rows}
    found = [
        (i, block)
        for i, block in enumerate(page)
        if (text := _one_line(block, _LEAD_CHARS))
        and id(block) not in shown
        and _RELEASE.match(_MARKUP.sub("", text, count=1).replace("**", ""))
    ]
    first = dated.rows[0][0]
    anchor = next((i for i, block in enumerate(page) if block is first), 0)
    nearest = sorted(found, key=lambda item: abs(item[0] - anchor))[:_RELEASE_LINES]
    return tuple(block for _, block in sorted(nearest, key=lambda item: item[0]))


def _fit(
    rows: Sequence[Block], options: Sequence[tuple[Block, ...]], limit: int
) -> tuple[tuple[Block, ...], int]:
    """The most context lines that leave room for a row, then as many rows as fit."""
    for extra in options:
        for count in range(len(rows), 0, -1):
            chosen = dict.fromkeys((*rows[:count], *extra))  # a release line can lead too
            trial = tuple(sorted(chosen, key=lambda b: b.start))
            if len(assemble(trial)[0]) <= limit:
                return trial, count
    return (), 0


def _latest(page: Sequence[Block], dated: _Dated, words: frozenset[str], limit: int) -> Pick | None:
    ordered = dated.rows[::-1] if dated.ascending else dated.rows
    newest = [row for row, _ in ordered[:_NEWEST]]
    release = _release_lines(page, dated)
    shown, count = _fit(newest, ((*dated.lead, *release), dated.lead, ()), limit)
    if not count:
        return None
    total = len(dated.rows)
    order = "oldest" if dated.ascending else "newest"
    note = f"These are the newest {count} of {total} dated rows; the table runs {order} first."
    # "most recent" as asked, and each of its words, which a short question names alone.
    answered = words | {word for phrase in words for word in phrase.split()}
    return Pick(shown, note, total - count, frozenset(answered))


def _on_date(dated: _Dated, written: str, key: Key, limit: int) -> Pick | None:
    year, month, _ = key
    rows = [
        row
        for row, at in dated.rows
        if at == key or (at == (year, month, 0) and prints_day(row.text, key))
    ]
    shown, count = _fit(rows, (dated.lead, ()), limit)
    if not count:
        return None
    total = len(dated.rows)
    note = f"The row holding {written}, of {total} dated rows."
    return Pick(shown, note, total - count, frozenset({written.casefold()}))


def dated_question(query: str) -> bool:
    """Whether a question asks for the latest value or names one full date."""
    return bool(latest_words(query) or update_words(query) or asked_date(query))


def dated_pick(page: Sequence[Block], query: str, limit: int) -> Pick | None:
    """The newest rows for a latest question, or the row holding a date the page writes
    in another form ("10/19" in its "2026-Oct" row for "10/19/2026").

    A date the page prints as asked is left to the row keys (passage_row_keys.py), which
    already find its row.
    """
    if (cues := update_words(query)) and (updates := dated_updates(page, query, cues, limit)):
        answered = frozenset(cues) | {word for cue in cues for word in cue.split()}
        return Pick(updates.blocks, "", 0, answered, updates)
    if words := frozenset(latest_words(query)):
        # "this week" asks for a time; its "week" names no table.
        dated = _dated_table(page, query, _words(" ".join(words)))
        return _latest(page, dated, words, limit) if dated else None
    if (named := asked_date(query)) is None:
        return None
    written, key = named
    if any(written.casefold() in compatible(block.text).casefold() for block in page):
        return None
    dated = _dated_table(page, query, frozenset(_words(written)))
    return _on_date(dated, written, key, limit) if dated else None
