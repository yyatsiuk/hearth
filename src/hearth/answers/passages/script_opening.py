"""The defining prose and first labelled fact table before an article's first subsection."""

import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from itertools import takewhile

from hearth.answers.passages.blocks import Block, is_list_item, table_rows, without_captions
from hearth.answers.passages.budget import Budget
from hearth.answers.passages.han import chinese_question, fold_han
from hearth.answers.passages.literal import QUOTED
from hearth.answers.passages.table_headers import cells
from hearth.engine.content import word_count
from hearth.output.sections import strip_links
from hearth.text.match_text import compatible

_SENTENCE = re.compile(r"[。\uff01\uff1f]|[.!?](?:\s|$)")
# An article without an H1 can introduce the subject before its parenthesized name or gloss.
_INTRO = re.compile(r"^([^\W\d_]+?)(?:\*\*|[(,])")


@dataclass(frozen=True, slots=True)
class Opening:
    lead: frozenset[int] = frozenset()
    box: frozenset[int] = frozenset()

    def rank(
        self, page: tuple[Block, ...], groups: tuple[tuple[int, ...], ...]
    ) -> tuple[tuple[int, ...], ...]:
        if not (self.lead or self.box):
            return groups
        leads = [(i,) for i, b in enumerate(page) if b.start in self.lead]
        box = {(i,) for i, b in enumerate(page) if b.start in self.box}
        # Within a box offered row by row, a field matching the question comes first.
        ranked_box = [g for g in groups if g in box]
        # A direct answer can live below the introduction. Give the strongest distinct
        # passage a place alongside the lead before filling with the other box rows.
        return tuple(
            dict.fromkeys(
                (*ranked_box[:1], *leads, *groups[:1], *ranked_box, *sorted(box), *groups)
            )
        )


def _plain(text: str) -> str:
    return strip_links(without_captions(text)).strip()


def _display(block: Block, text: str) -> Block:
    if text == block.text:
        return block
    # Keep the owning row or paragraph and its authored span across display budgets.
    return replace(
        block,
        text=text,
        linked_text=block.text,
        words=word_count(text),
        source_end_word=block.source_end_word or block.word_start + block.words,
    )


def _labelled(table: Block) -> bool:
    rows = [cells(line) for line in table.text.splitlines()[2:]]
    if not rows or any(len(row) != 2 for row in rows):
        return False
    labels = [_plain(label) for label, value in rows if label and value and label != value]
    # A table may state just one property. Repeated numbered records are a series.
    fields = {re.sub(r"\d+", "", label).strip() for label in labels} - {""}
    return bool(fields) and (len(labels) == 1 or len(fields) > 1)


def _named_runs(
    query: str, runs: re.Pattern[str], names: set[str], printed: set[str], title: str
) -> frozenset[str]:
    # When the spelling occurs only through folding, distinguish a subject followed
    # by a predicate (银湾多深) from a longer place name (银湾水库多深).
    literal_titles = runs.findall(title)
    matched = {
        fold_han(run)
        for run in runs.findall(query)
        if run in printed or any(t in run for t in literal_titles)
    }
    for run in runs.findall(QUOTED.sub(" ", query)):
        topic = run.removeprefix("请问").removeprefix("請問")
        form = fold_han(topic)
        if topic.startswith(tuple(printed)) or any(
            form.startswith(n) and (form == n or form[len(n)] in "的是有在从從距多几幾何哪最")
            for n in names
        ):
            matched.add(fold_han(run))
    return frozenset(matched)


def _intro(
    page: tuple[Block, ...], query: str, runs: re.Pattern[str]
) -> tuple[list[int], int | None, frozenset[str]]:
    # A masthead may precede the H1. With no H1 the introduction ends at the first
    # section; an H2 heading and its records cannot stand in for a page title.
    heading = next((h for b in page for h in b.path if not h.caption and not h.table), None)
    root = heading if heading and heading.level == 1 else None
    start = next((i for i, b in enumerate(page) if root in b.path), 0) if root else 0
    top = tuple(
        takewhile(lambda b: all(h == root or h.table or h.caption for h in b.path), page[start:])
    )
    box = next((i for i, b in enumerate(top, start) if b.kind == "table" and _labelled(b)), None)
    fold = root is not None and chinese_question(query)
    title = compatible(root.subject_title or root.title) if root else ""
    printed = set(runs.findall(title))
    if fold:
        title = fold_han(title)
    names = set(runs.findall(title))
    prose = {}
    for i, b in enumerate(top, start):
        if b.kind != "prose" or is_list_item(b.text):
            continue
        # A related-page link can begin with the subject too (the JAXA countdown).
        if "](" in b.text and not strip_links(b.text, keep_labels=False).strip():
            continue
        text = compatible(_plain(b.text))
        if fold:
            # A lead can print the full H1 in the other spelling, including after an alias.
            printed.update(n for n in re.findall(r"\*\*([^*]+)\*\*", text) if fold_han(n) == title)
            text = fold_han(text)
        plain = text.replace("**", "")
        if _SENTENCE.search(text) or any(plain.startswith(n) and plain != n for n in names):
            prose[i] = text
    definitions = {}
    for i, text in prose.items():
        m = _INTRO.match(text.removeprefix("**"))
        if m and runs.fullmatch(m[1]) and (m[1] in title if root else i == next(iter(prose))):
            definitions[i] = m[1]
            names.add(m[1])
    named = (
        _named_runs(query, runs, names, printed, root.title)
        if root and fold
        else frozenset(n for n in names if n in query)
    )
    if not root and not definitions:
        return [], box, named
    if not prose:
        return [], box, named
    # The full subject's definition precedes a shorter bold name (which can be a redirect).
    lead = max(
        prose,
        key=lambda i: (
            definitions.get(i) == title and bool(title),
            i in definitions and prose[i].startswith("**"),
            any(prose[i].startswith(n) for n in names),
        ),
    )
    leads = [lead]
    # In an unheaded article the subject can introduce consecutive defining paragraphs.
    if not root and named:
        query = fold_han(query) if fold else query
        while (next_i := leads[-1] + 1) in prose and any(
            prose[next_i].startswith(n) for n in names if n in query
        ):
            leads.append(next_i)
    # A long link can split the defining sentence before its value. Keep pieces of
    # that same paragraph through its first sentence boundary.
    while (
        (next_i := leads[-1] + 1) < start + len(top)
        and page[next_i].source_word
        and page[next_i].source == page[leads[-1]].source
        and not _SENTENCE.search(_plain(page[leads[-1]].text))
    ):
        leads.append(next_i)
    return leads, box, named


def opening_subjects(page: tuple[Block, ...], query: str, runs: re.Pattern[str]) -> frozenset[str]:
    leads, box, named = _intro(page, query, runs)
    return named if leads or box is not None else frozenset()


def _compact_row(row: Block) -> Block:
    header = row.path[-1]
    line = _plain(header.line)
    header = replace(header, line=line, words=word_count(line))
    return replace(_display(row, _plain(row.text)), path=(*row.path[:-1], header))


def _asked_fields(
    page: tuple[Block, ...], box: int, labels: frozenset[str], limit: int
) -> tuple[tuple[Block, ...], Opening]:
    # Even if the unit or a suffix is rarer, a complete property label names its value.
    # Offer just those rows. Other fields and the lead need their own evidence.
    rows = tuple(table_rows(page[box]))
    fields = frozenset(
        row.start
        for row in rows
        if len(parts := cells(row.text.splitlines()[0])) == 2
        and _plain(parts[1])
        and compatible(_plain(parts[0])).strip("*") in labels
    )
    if not fields:
        return page, Opening()
    prepared = [*page[:box], *rows, *page[box + 1 :]]
    budget = Budget(tuple(prepared), limit)
    for i, row in enumerate(rows, box):
        if row.start in fields and not budget.add(i):
            prepared[i] = _compact_row(row)
    return tuple(prepared), Opening(box=fields)


def prepare_opening(
    page: tuple[Block, ...],
    query: str,
    limit: int,
    runs: re.Pattern[str],
    labels: frozenset[str],
    common_only: Callable[[], bool],
) -> tuple[tuple[Block, ...], Opening]:
    if not page:
        return page, Opening()
    leads, box, named = _intro(page, query, runs)
    if not leads and box is None:
        return page, Opening()
    if not named and not common_only():
        return _asked_fields(page, box, labels, limit) if box is not None else (page, Opening())
    prepared = list(page)
    lead_starts = frozenset(page[i].start for i in leads)
    indices = [*leads] if box is None else [*leads, box]
    indices.sort()
    compact = not Budget(page, limit).add(*indices)
    if compact:
        for i in leads:
            prepared[i] = _display(page[i], _plain(page[i].text))
    if box is None:
        return tuple(prepared), Opening(lead_starts)
    # The same source row owns its history whether the whole box fits or just a
    # few fields do. When links consume the space, display their printed labels.
    rows = tuple(_compact_row(row) if compact else row for row in table_rows(page[box]))
    if not rows:
        return tuple(prepared), Opening(lead_starts)
    prepared[box : box + 1] = rows
    # Keep one-cell captions and group labels with a fitting box. When only individual
    # fields fit, offer its labelled values ahead of display furniture.
    keep_all = Budget(tuple(prepared), limit).add(
        *(i for i, b in enumerate(prepared) if b.start in lead_starts or box <= i < box + len(rows))
    )
    facts = frozenset(
        row.start for row in rows if keep_all or (len(parts := cells(row.text)) == 2 and all(parts))
    )
    return tuple(prepared), Opening(lead_starts, facts)
