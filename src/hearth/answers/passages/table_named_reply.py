"""Put the rows a question names into the reply before any other row, or say which are not.

This runs on the finished selection, so it holds however the reply was chosen: a focused
row pick, ranked passages or a whole table. It acts when a question names several keys, or
asks for the row after or before a named one, which also gets both rows beside it in the
page's order. One key alone is left to the picker that chose its table and column.
"""

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace

from hearth.answers.passages.blocks import Block, assemble, blocks
from hearth.answers.passages.column_runs import column_tables
from hearth.answers.passages.excerpt import Selection
from hearth.answers.passages.history import History
from hearth.answers.passages.labelled import product_price_history
from hearth.answers.passages.ranked_select import _focused_selection
from hearth.answers.passages.table_blocks import Table, parse_tables
from hearth.answers.passages.table_named_rows import (
    At,
    Named,
    find_named,
    may_name,
    plain_cell,
)
from hearth.answers.passages.tables import Question, projected_column
from hearth.text.markdown_cells import cells

# A question for the row beside a named one, in the languages the passage code reads.
# These words take the key that follows them: "after 1.4", "the release preceding 1.4".
_ASKED_OF = re.compile(
    r"\b(?:after|before|next|previous(?:ly)?|prior|preced(?:e|es|ed|ing)|follow(?:s|ed|ing)?"
    r"|succeed(?:s|ed|ing)?|successors?|predecessors?"
    r"|nach|vor|nächste[nrs]?|vorherige[nrs]?|vorige[nrs]?|nachfolger|vorgänger|folgte?"
    r"|après|avant|suivante?|suivi|précède|précédente?"
    r"|después|antes|siguiente|anterior|sucesor|depois|seguinte|dopo|successiv[oa]|precedente)\b"
    r"|после|перед|следующ|предыдущ|після|наступн|попередн",
    re.I,
)
# These follow their key: "1.4's successor", "1.4之后". "1.4 before the upgrade" asks for
# nothing beside the row: its "before" takes the upgrade.
_ASKED_AFTER = re.compile(
    r"\b(?:successor|predecessor|was followed|was preceded|was succeeded|danach|davor)\b"
    r"|之后|之後|之前|以后|以前|下一|上一|前一|后一|後一|后续|接下来"
    r"|の後|の次|の前|次の|前の|直後|直前|後継"
    r"|다음|이전|직후|직전|후속",
    re.I,
)
_MAX_NAMED = 6
_GAP_CHARS = 30  # "after the release 2.14.0": how far the relation word may stand from its key
_JOINING = re.compile(r"\b(?:and|or|vs)\b")


@dataclass(frozen=True, slots=True)
class _Reply:
    """The rows picked so far and how they are written."""

    tables: tuple[Table, ...]
    question: Question
    compact: bool = False

    def render(self, picked: frozenset[At]) -> tuple[Block, ...]:
        chosen: dict[int, list[int]] = {}
        for t, row in sorted(picked):
            chosen.setdefault(t, []).append(row)
        return tuple(
            self.tables[t].render(
                tuple(self.tables[t].rows[i] for i in rows),
                projected_column(self.tables[t], self.question),
                compact=self.compact,
            )
            for t, rows in chosen.items()
        )

    def fits(self, picked: frozenset[At], rest: Sequence[Block], limit: int) -> bool:
        trial = sorted((*self.render(picked), *rest), key=lambda b: b.start)
        return len(assemble(tuple(trial))[0]) <= limit


def _neighbours(tables: Sequence[Table], named: Sequence[At]) -> Iterator[At]:
    """The rows on each side, across a run of tables that share their column names."""
    runs: list[list[At]] = []
    previous: tuple[str, ...] = ()
    for t, table in enumerate(tables):
        columns = tuple(plain_cell(c).casefold() for c in cells(table.headers[0]))
        if columns != previous:
            runs.append([])
        previous = columns
        runs[-1].extend((t, i) for i in range(len(table.rows)))
    order = {at: (run, n) for run in runs for n, at in enumerate(run)}
    for at in named:
        run, n = order[at]
        yield from (*run[max(0, n - 1) : n], *run[n + 1 : n + 2])


def _row_cells(line: str) -> frozenset[str]:
    return frozenset(filter(None, map(plain_cell, cells(line))))


def _shown(tables: Sequence[Table], text: str) -> frozenset[At]:
    """The rows the reply prints, whole or cut down to some of their columns."""
    lines = [_row_cells(line) for line in text.splitlines() if line.startswith("|")]
    printed = frozenset().union(*lines)
    found = set()
    for t, table in enumerate(tables):
        for i, row in enumerate(table.rows):
            label = plain_cell(row.label)
            if label in printed and row.lines:
                own = _row_cells(row.lines[0])
                if any(label in line and line <= own for line in lines):
                    found.add((t, i))
    return frozenset(found)


def _within(block: Block, tables: Sequence[Table]) -> bool:
    return any(
        (table.caption_start or table.block).start
        <= block.start
        < table.block.start + len(table.block.text)
        for table in tables
    )


def _rebuild(
    chosen: Selection,
    reply: _Reply,
    wanted: Sequence[At],
    keep_others: bool,
    limit: int,
    seen: History | None,
) -> tuple[Selection, frozenset[At]]:
    """The wanted rows first, then what the reply already had, while it fits."""
    if not reply.fits(frozenset(wanted), (), limit):
        reply = replace(reply, compact=True)  # links as labels before any named row goes
    owners = [reply.tables[t] for t in {t for t, _ in wanted}]
    others: list[At] = []
    if keep_others:
        others = sorted(
            at for at in _shown(reply.tables, chosen.excerpt.text) if reply.tables[at[0]] in owners
        )
    picked: frozenset[At] = frozenset()
    for at in (*wanted, *others):
        if reply.fits(picked | {at}, (), limit):
            picked |= {at}
    if not picked:
        return chosen, _shown(reply.tables, chosen.excerpt.text)
    rest: tuple[Block, ...] = ()
    for block in chosen.visible:
        if not _within(block, owners) and reply.fits(picked, (*rest, block), limit):
            rest = (*rest, block)
    page = tuple(sorted((*reply.render(picked), *rest), key=lambda b: b.start))
    built = _focused_selection(page, seen, chosen.excerpt.total_words, limit=limit)
    old = chosen.excerpt
    excerpt = replace(
        built.excerpt,
        more=old.more,
        more_sections=old.more_sections,
        budget_limited=old.budget_limited,
        update_omission=old.update_omission,
        absent=old.absent,
        note=old.note,
    )
    earlier = tuple(dict.fromkeys((*chosen.earlier, *built.earlier)))
    return replace(built, excerpt=excerpt, earlier=earlier), picked


def _quoted(keys: Sequence[str]) -> str:
    shown = ", ".join(f'"{key}"' for key in keys[:_MAX_NAMED])
    more = len(keys) - _MAX_NAMED
    return f"{shown} and {more} more" if more > 0 else shown


def _beside_asked(text: str, key: str) -> bool:
    """Whether a word for the row next door stands by the key."""
    for at in re.finditer(re.escape(key), text):
        gaps = [(text[w.end() : at.start()], 3) for w in _ASKED_OF.finditer(text[: at.start()])]
        gaps += [(text[at.end() : w.start()], 2) for w in _ASKED_AFTER.finditer(text, at.end())]
        # Japanese and Korean put a particle or a noun between the key and the word.
        gaps += [(text[w.end() : at.start()], 1) for w in _ASKED_AFTER.finditer(text[: at.start()])]
        if any(len(gap) <= _GAP_CHARS and len(gap.split()) <= most for gap, most in gaps):
            return True
    return False


def _homes(
    keys: Sequence[tuple[str, tuple[At, ...]]], shown: frozenset[At]
) -> dict[str, tuple[At, ...]]:
    """Each key's rows in one table: one already shown, else the one holding most keys."""
    held = [t for _, rows in keys for t in {t for t, _ in rows}]
    homes: dict[str, tuple[At, ...]] = {}
    for key, rows in keys:
        best = min(
            {t for t, _ in rows},
            key=lambda t: (
                not shown.intersection(at for at in rows if at[0] == t),
                -held.count(t),
                t,
            ),
        )
        homes[key] = tuple(at for at in rows if at[0] == best)
    return homes


def _still_absent(chosen: Selection, text: str, shown: Sequence[str]) -> str:
    """No line for missing words when the question is only keys whose rows are now shown."""
    for key in shown:
        text = text.replace(key, " ")
    return chosen.excerpt.absent if re.search(r"\w", _JOINING.sub(" ", text)) else ""


def _notes(
    chosen: Selection,
    named: Named,
    asked: Sequence[tuple[str, tuple[At, ...]]],
    picked: frozenset[At],
    text: str,
) -> Selection:
    left = [key for key, rows in asked if not picked.intersection(rows)]
    if asked:
        shown = [key for key, rows in asked if picked.intersection(rows)]
        absent = _still_absent(chosen, text, shown)
        chosen = replace(chosen, excerpt=replace(chosen.excerpt, absent=absent))
    # The line for words the page lacks already names a key that is nowhere on it.
    unheld = [key for key in named.unheld if f'"{key}"' not in chosen.excerpt.absent]
    lines = [chosen.excerpt.note]
    if left:
        lines.append(
            f"The table has rows for {_quoted(left)} that did not fit this reply; "
            "ask for them alone."
        )
    if unheld:
        lines.append(f"No table row in the text read is keyed {_quoted(unheld)}.")
    note = " ".join(filter(None, lines))
    return replace(chosen, excerpt=replace(chosen.excerpt, note=note))


def with_named_rows(
    chosen: Selection, markdown: str, query: str, limit: int, seen: History | None
) -> Selection:
    """The selection with every row the question names, as far as the budget allows."""
    if not may_name(query):
        return chosen
    page = column_tables(product_price_history(blocks(markdown, limit), query))
    tables = tuple(parse_tables(page))
    named = find_named(tables, query) if tables else Named()
    held = tuple((key, rows) for key, rows in named.keys if rows)
    text = plain_cell(query)
    beside = frozenset(key for key, _ in held if _beside_asked(text, key))
    asked = held if len(held) >= 2 else tuple(item for item in held if item[0] in beside)
    if not asked and not named.unheld:
        return chosen
    picked = _shown(tables, chosen.excerpt.text)
    homes = _homes(asked, picked)
    first = [rows[0] for rows in homes.values()]
    near = _neighbours(tables, [at for key, rows in homes.items() if key in beside for at in rows])
    every = (at for rows in homes.values() for at in rows)
    wanted = tuple(dict.fromkeys((*first, *every, *near)))
    if not picked.issuperset(wanted):
        reply = _Reply(tables, Question.parse(query))
        # Rows the reply picked beside a neighbour would read as the ones next to it.
        chosen, picked = _rebuild(chosen, reply, wanted, not beside, limit, seen)
    return _notes(chosen, named, asked, picked, text)
