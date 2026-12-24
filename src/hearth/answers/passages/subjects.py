"""A table the question names by its subject is kept whole, with the line that dates it.

A multi-part question about a fund ("expense ratio; 10 year average annual total return
as of; ...") was answered with prose and calendar-year tables while the page's own
"Expense ratio" and "Total returns" tables, and their "as of" line, were skipped
(investor.vanguard.com, 2026-11-26). The Federal Reserve's open market page lost its
"target federal funds rate or range" table to paragraphs that mention the range.
"""

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace

from hearth.answers.passages.blocks import Block, Heading, assemble
from hearth.answers.passages.excerpt import Selection
from hearth.answers.passages.table_blocks import Row, Table, parse_tables
from hearth.answers.passages.table_headers import explicit_caption, table_caption
from hearth.answers.passages.tables import Question, _phrase
from hearth.answers.passages.tables import _words as _row_words
from hearth.output.sections import strip_links
from hearth.text.markdown_cells import cells
from hearth.text.match_text import compatible

_WORD = re.compile(r"[^\W_]+")
_YEAR = re.compile(r"(?:19|20)\d{2}")
_AS_OF = re.compile(r"\bas of\b.*\d|\d.*\bas of\b", re.I)
_STOP = frozenset(
    ("a", "an", "the", "of", "for", "and", "or", "to", "in", "on", "by", "as", "at", "is",
     "are", "what", "which", "how", "with", "from", "per", "vs", "s")
)  # fmt: skip
_SHARE = 0.5  # of the budget, for all subject tables together
_LOOK_BACK = 6  # blocks between a section's "as of" line and its table
_STRONG = 4  # shared words that name a long heading's subject on their own


def _words(text: str) -> frozenset[str]:
    words = (w.casefold() for w in _WORD.findall(compatible(text)))
    return frozenset(w[:-1] if len(w) > 3 and w.endswith("s") else w for w in words) - _STOP


def _filed(path: tuple[Heading, ...]) -> int:
    """The depth of the heading a table is filed under, past its caption or date line."""
    k = len(path) - 1
    while k >= 0 and (path[k].table or path[k].caption or _AS_OF.search(path[k].title)):
        k -= 1
    return k


def _owner(page: Sequence[Block], i: int) -> tuple[Heading, int] | None:
    """The heading a table is filed under; for a year heading, the sibling above it."""
    path = page[i].path
    k = _filed(path)
    if k < 0:
        return None
    if not _YEAR.fullmatch(path[k].title.strip()):
        return path[k], k
    for block in reversed(page[:i]):
        j = _filed(block.path)
        if (
            j == k
            and block.path[:k] == path[:k]
            and not _YEAR.fullmatch(block.path[k].title.strip())
        ):
            return block.path[k], k
    return None


def _subject(page: Sequence[Block], i: int, owner: Heading) -> frozenset[str]:
    """A table's own caption names its subject; without one, the heading it is filed under.

    A "Periodic fees" table under "Calibration intervals" does not answer a question about
    calibration intervals.
    """
    for heading in reversed(page[i].path):
        if heading.caption and explicit_caption(heading.title):
            return _words(heading.title)
    caption = " ".join(b.text for b in table_caption(page, i) if not _AS_OF.search(b.text))
    return _words(caption or owner.title)


def _names(subject: frozenset[str], question: frozenset[str]) -> bool:
    shared = subject & question
    return len(shared) >= 2 and (2 * len(shared) >= len(subject) or len(shared) >= _STRONG)


def _as_of(page: Sequence[Block], i: int) -> int | None:
    for j in range(i - 1, max(-1, i - 1 - _LOOK_BACK), -1):
        block = page[j]
        if block.path != page[i].path or block.kind != "prose":
            return None
        if len(block.text) <= 60 and _AS_OF.search(block.text):
            return j
    return None


def subject_tables(
    page: tuple[Block, ...], query: str, limit: int
) -> tuple[tuple[Block, ...], tuple[tuple[int, ...], ...]]:
    """The page, with year tables filed under their subject, and the groups to keep."""
    question = _words(query)
    groups: list[tuple[int, ...]] = []
    seen: set[int] = set()
    room = int(limit * _SHARE)
    blocks = list(page)
    for i, block in enumerate(page):
        filed = _owner(page, i) if block.kind == "table" else None
        if (
            filed is None
            or filed[0].number in seen
            or not _names(_subject(page, i, filed[0]), question)
        ):
            continue
        owner, k = filed
        # The first table under a subject is its latest (a year's table, "Recent returns").
        seen.add(owner.number)
        if owner is not block.path[k]:
            blocks[i] = replace(block, path=(*block.path[:k], owner, *block.path[k:]))
        # A date line the reader made the table's caption already travels with it.
        dated = None if k < len(block.path) - 1 else _as_of(page, i)
        group = (i,) if dated is None else (dated, i)
        size = sum(len(page[j].text) + 2 for j in group) + len(owner.line)
        if size <= room:
            groups.append(group)
            room -= size
    return tuple(blocks), tuple(groups)


_ANNOTATION = re.compile(r"\(|\\?\[")
_BREAK = re.compile(r"<br\s*/?>", re.I)
_EMPHASIS = re.compile(r"(\*{1,3}|_{1,3})([^*_\n]+?)\1")
_AMOUNT = (
    r"(?:[+-]?(?:\d+(?:[.,]\d+)*|\.\d+)|"
    r"(?:zero|one(?!\s+of\b)|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|"
    r"thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|"
    r"forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand|million|billion)\b)"
)
_READING = (
    r"\s*(?:[:=]\s*)?(?:(?:is|was|of|at|measures|averages|measured|recorded|"
    r"about|approximately)\s+){0,4}[$€£]?" + _AMOUNT
)


def _columns(table: Table, question: Question) -> dict[int, tuple[str, ...]]:
    fields: dict[int, tuple[str, ...]] = {}
    for line in (table.headers[0], *table.headers[2:]):
        for i, cell in enumerate(cells(line)):
            if i == table.label_column or not cell:
                continue
            plain = strip_links(cell)
            # The measurement's name precedes its units, reference marks or a qualifier.
            for label in (plain, _ANNOTATION.split(plain, maxsplit=1)[0]):
                terms = _row_words(label)
                if _phrase(terms, question.phrase) and len(terms) > len(fields.get(i, ())):
                    fields[i] = terms
    return fields


@dataclass(frozen=True, slots=True)
class _CellAnswer:
    table: Table
    row: Row
    key: tuple[str, ...]
    fields: frozenset[tuple[str, ...]]
    values: tuple[str, ...]


def _matches(table: Table, question: Question) -> Iterator[_CellAnswer]:
    fields = _columns(table, question)
    if not fields:
        return
    for row in table.rows:
        parts = cells(row.lines[0])
        found = {i for i in fields if i < len(parts) and parts[i].strip()}
        if not found:
            continue
        for i, cell in enumerate(parts):
            if i in fields or not cell:
                continue
            # A separate alias or designation can follow the actual label on a second line.
            key = _row_words(_BREAK.split(strip_links(cell), maxsplit=1)[0])
            if not _phrase(key, question.phrase) or all(w.isdecimal() for w in key):
                continue
            labels = frozenset(fields[j] for j in found)
            named = question.names.issuperset(key)
            if named or (i == table.label_column and question.words <= set(key).union(*labels)):
                yield _CellAnswer(
                    table, row, key, labels, tuple(strip_links(parts[j]) for j in sorted(found))
                )
                break


def _states_measurement(
    body: str, key: tuple[str, ...], field: tuple[str, ...], named_heading: bool
) -> bool:
    """Bind the value to this subject's field before a legacy row can replace it."""
    owner = r"\b" + r"[\s-]+".join(map(re.escape, key)) + r"\b"
    label = r"\b" + r"[\s-]+".join(map(re.escape, field)) + r"\b"
    subject = owner + r"(?:['\u2019]s|\s+(?:has|had|with)(?:\s+an?)?)?\s+"
    # Subjects can precede the field or qualify it ("boiling point of Vessel 3 contents").
    qualified = label + r"\s+(?:of|for)\s+(?:the\s+)?" + owner
    qualified += r"(?:\s+(?-i:[a-z]+)(?=\s+(?:is|was)\b))?"
    labels = [subject + label, qualified, r"\bfor\s+" + owner + r",\s+(?:the\s+)?" + label]
    if re.search("(?:" + "|".join(labels) + ")" + _READING, body, re.I):
        return True
    # An authored value can also qualify the field directly, as in "a 12 ms cycle time".
    if re.search(subject + _AMOUNT + r"[\s-]+(?:\w+[\s-]+)?" + label, body, re.I):
        return True
    # Only an unqualified field can inherit the record's subject. A trailing
    # "for Lark" instead assigns the reading to another model.
    start = r"(?:^|[.!?;]\s+)(?:(?:the|its)\s+)?" + label
    for match in re.finditer(start + _READING, body, re.I):
        tail = body[match.end() :]
        qualifier = re.match(r"(?:\s+[\w/%°-]+){0,2}\s+for\s+", tail, re.I)
        if qualifier:
            if re.match(owner + r"(?=\s*(?:$|[.,;!?]))", tail[qualifier.end() :], re.I):
                return True
        elif named_heading:
            return True
    return False


def _already_answered(answer: _CellAnswer, chosen: Selection, question: Question) -> bool:
    if all(line in chosen.excerpt.text for line in (*answer.table.headers, *answer.row.lines)):
        return True
    # A passage explicitly about the requested field can give its value in prose or
    # answer a more specific question (for example why this measurement changed).
    other = question.words.difference(answer.key, *answer.fields)
    missing = set(answer.fields)
    for block in chosen.visible:
        if block.kind != "prose":
            continue
        body = strip_links(block.text)
        text = " ".join([*(h.title for h in block.path), body])
        tokens = _row_words(text)
        phrase = " " + " ".join(tokens) + " "
        if not _phrase(answer.key, phrase):
            continue
        named_heading = bool(block.path and _row_words(block.path[-1].title) == answer.key)
        plain = _EMPHASIS.sub(r"\2", compatible(body))
        missing = {
            f for f in missing if not _states_measurement(plain, answer.key, f, named_heading)
        }
        if not missing:
            return True
        if (
            other.intersection(tokens) and any(set(f).intersection(tokens) for f in answer.fields)
        ) or (other and any(set(f) <= set(tokens) for f in answer.fields)):
            return True
        if any(_phrase(f, phrase) for f in answer.fields) and all(
            re.search(rf"(?<!\w){re.escape(v)}(?!\w)", body) for v in answer.values
        ):
            return True
    return False


_REFERENCE = re.compile(r"\b(?:table|figure|exhibit|schedule|section)\s+\d+(?:\.\d+)*\b", re.I)


def missed_field(
    page: tuple[Block, ...], query: str, limit: int, chosen: Selection
) -> tuple[Block, ...]:
    """Replace a missed lookup only when one row best identifies the requested field(s)."""
    if not any(b.kind == "table" for b in page):
        return ()
    # "Table 1.2 ... by subject" asks for a table; 1.2 is not a value to look a row up by.
    question = Question.parse(_REFERENCE.sub(" ", query))
    if len(question.words) < 2:
        return ()
    best = 0
    winner: _CellAnswer | None = None

    def possible(block: Block) -> bool:
        # The key is a printed name, or the whole question is accounted for by the
        # key and column. Skip decoding unrelated tables while retaining their source context.
        text = block.text.casefold()
        return any(name in text for name in question.names) or all(
            w in text for w in question.words
        )

    for table in parse_tables(page, include=possible):
        for answer in _matches(table, question):
            score = len(frozenset().union(*answer.fields))
            if score > best:
                best, winner = score, answer
            elif score == best:
                winner = None
    if winner is None or _already_answered(winner, chosen, question):
        return ()
    focused = (winner.table.render((winner.row,), None),)
    return focused if len(assemble(focused)[0]) <= limit else ()
