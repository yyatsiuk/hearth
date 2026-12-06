"""The defining prose and first labelled fact table before an article's first subsection."""

import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from itertools import takewhile
from unicodedata import category, name

from hearth.answers.passages.blocks import Block, is_list_item, table_rows, without_captions
from hearth.answers.passages.budget import Budget
from hearth.answers.passages.han import chinese_question, fold_han
from hearth.answers.passages.literal import QUOTED
from hearth.engine.content import word_count
from hearth.output.sections import strip_links
from hearth.text.markdown_cells import cells
from hearth.text.match_text import compatible

_SENTENCE = re.compile(r"[。\uff01\uff1f]|[.!?](?:\s|$)")
# An article without an H1 can introduce the subject before its parenthesized name or gloss.
_INTRO = re.compile(r"^([^\W\d_]+?)(?:\*\*|[(,])")


@dataclass(frozen=True, slots=True)
class Opening:
    lead: frozenset[int] = frozenset()
    box: frozenset[int] = frozenset()
    measured: bool = False

    def rank(
        self, page: tuple[Block, ...], groups: tuple[tuple[int, ...], ...]
    ) -> tuple[tuple[int, ...], ...]:
        if not (self.lead or self.box):
            return groups
        leads = [(i,) for i, b in enumerate(page) if b.start in self.lead]
        box = {(i,) for i, b in enumerate(page) if b.start in self.box}
        if self.measured:
            return tuple(dict.fromkeys((*sorted(box), *groups)))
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


def _visible_field(text: str) -> str:
    return compatible(_plain(text)).replace("**", "").strip("*")


def _subject(block: Block) -> str:
    return next(
        (_visible_field(h.subject_title or h.title) for h in block.path if h.level == 1), ""
    )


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


_NUMBER = r"[+-]?\d+(?:,\d{3})*(?:\.\d+)?"
_VALUE = re.compile(rf"(?P<amount>{_NUMBER})\s*(?P<unit>[^\W\d_][\w/·^%-]*)")
# The same possessive suffixes are discounted when weighting a subject mention.
POSSESSIVE_SUFFIXES = ("的", "の", "의")


def _script(letter: str) -> str:
    return name(letter, "").partition(" ")[0]


def printed_unit(page: tuple[Block, ...], tail: str, visible: Callable[[str], str]) -> bool:
    """An ambiguous 'what' asks for a quantity when a number on the page carries its unit."""
    if not tail:
        return False
    script = _script(tail[0])

    def continues(letter: str) -> bool:
        return category(letter) == "Lm" or _script(letter) == script

    # A change of script can separate the unit from the rest of an unspaced question.
    stop = next((i for i, ch in enumerate(tail) if not continues(ch)), len(tail))
    unit = tail[:stop]
    pattern = re.compile(rf"\d\s*{re.escape(unit)}")
    for block in page:
        if block.kind == "code" or unit not in block.text:
            continue
        text = visible(block.text)
        if any(
            m.end() == len(text) or not continues(text[m.end()]) for m in pattern.finditer(text)
        ):
            return True
    return False


def _statement(stem: str, subject: str) -> str:
    owner = rf"(?:{re.escape(subject)}[{''.join(POSSESSIVE_SUFFIXES)}]?)?" if subject else ""
    return rf"(?:^|[。.!?])\s*{owner}{re.escape(stem)}\s*"


def defining_measurement(text: str, stem: str, subject: str) -> bool:
    """The lead states the page subject's property where the question puts its blank."""
    return len(stem) >= 2 and bool(re.search(_statement(stem, subject) + _VALUE.pattern, text))


def _complete_label(label: str, stem: str) -> bool:
    # A mixed-script field can end in a syllabic suffix. A single attached
    # particle in that same script need not be part of the printed label.
    if label == stem:
        return True
    suffix = stem[len(label) :]
    if len(suffix) != 1:
        return False
    script, _, description = name(suffix, "").partition(" ")
    return (
        description.startswith(("LETTER ", "SYLLABLE "))
        and name(label[-1], "").startswith(script + " ")
        and any(not name(ch, "").startswith(script + " ") for ch in label)
    )


def measured_field(
    label: str,
    value: str,
    slot: tuple[str, str],
    lead: str,
    subject: str,
    page: tuple[Block, ...],
    visible: Callable[[str], str],
) -> bool:
    """Prefer a complete measured field, or a shorter one corroborated by the lead."""
    stem, tail = slot
    if len(label) < 2 or not stem.startswith(label) or not (match := _VALUE.match(value)):
        return False
    unit = match["unit"]
    amount = match["amount"].replace(",", "")
    # The lead may omit thousands separators or put a space before the unit.
    reading = rf"\s*({_NUMBER})\s*{re.escape(unit)}(?![\da-zA-Z/·^%])"

    def agrees(field: str) -> bool:
        return any(
            m[1].replace(",", "") == amount for m in re.finditer(re.escape(field) + reading, lead)
        )

    if _complete_label(label, stem) or agrees(stem):
        return True
    # A shorter label needs the stated unit in the question too. A separate
    # assertion of the entire longer field can name its owner explicitly. An old
    # survey's reading or a different owner's field cannot settle it.
    if tail != unit or not agrees(label):
        return False
    statement = re.compile(_statement(stem, subject) + reading)
    return not any(
        b.kind == "prose"
        and (stem in b.text or "](" in b.text or "*" in b.text)
        and statement.search(visible(b.text))
        for b in page
    )


def _asked_fields(
    page: tuple[Block, ...],
    box: int,
    labels: frozenset[str],
    limit: int,
    slot: tuple[str, str] | None,
    leads: list[int],
) -> tuple[tuple[Block, ...], Opening]:
    # Even if the unit or a suffix is rarer, a complete property label names its value.
    # Offer just those rows. Other fields and the lead need their own evidence.
    rows = tuple(table_rows(page[box]))

    lead = " ".join(_visible_field(page[i].text) for i in leads) if slot else ""
    subject = _subject(page[box])
    exact: set[int] = set()
    measured: set[int] = set()
    for row in rows:
        parts = cells(row.text.splitlines()[0])
        if len(parts) != 2 or not (value := _visible_field(parts[1])):
            continue
        label = _visible_field(parts[0])
        if slot and measured_field(label, value, slot, lead, subject, page, _visible_field):
            measured.add(row.start)
        if label in labels:
            exact.add(row.start)
    fields = frozenset(measured or exact)
    if not fields:
        return page, Opening()
    prepared = [*page[:box], *rows, *page[box + 1 :]]
    budget = Budget(tuple(prepared), limit)
    for i, row in enumerate(rows, box):
        if row.start in fields and not budget.add(i):
            prepared[i] = _compact_row(row)
    return tuple(prepared), Opening(box=fields, measured=bool(measured))


def prepare_opening(
    page: tuple[Block, ...],
    query: str,
    limit: int,
    runs: re.Pattern[str],
    labels: frozenset[str],
    slot: tuple[str, str] | None,
    common_only: Callable[[], bool],
) -> tuple[tuple[Block, ...], Opening]:
    if not page:
        return page, Opening()
    leads, box, named = _intro(page, query, runs)
    if not leads and box is None:
        return page, Opening()
    if not named:
        common = common_only()
        offered = (page, Opening())
        if box is not None and (not common or slot):
            offered = _asked_fields(
                page, box, frozenset() if common else labels, limit, slot, leads
            )
        elif slot and box is None:
            fitting = frozenset(
                page[i].start
                for i in leads
                if defining_measurement(_visible_field(page[i].text), slot[0], _subject(page[i]))
                and Budget(page, limit).add(i)
            )
            if fitting:
                offered = (page, Opening(lead=fitting))
        if not common or offered[1].measured or offered[1].lead:
            return offered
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
