"""Keep a requested field with the values the author printed under it.

Match a label against the question in the page's own script. Adjacent digits, clock
ranges, table cells and lists provide the structure; no address format or translation
of every possible field name is required. Preserve the author's words and order.
"""

import re
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import replace

from hearth.engine.text_price import shows_price
from hearth.evidence_values import has_amount
from hearth.passage_blocks import Block, Heading, assemble, is_list_item
from hearth.passage_table_headers import cells
from hearth.search.words import STOP, fold, has_unspaced, script_words, tokens

# A pair of clocks is more specific than a decimal or a date on a news or event page.
_NUMERAL = r"[\d\u3007零一二三四五六七八九十]{1,3}"
_CLOCK = (
    rf"(?:\d{{1,2}}[:.\uff1a]\d{{2}}|{_NUMERAL}(?:時|时|시)(?:{_NUMERAL}(?:分|분))?"
    r"|\d{1,2}\s?h(?:\d{2})?(?!\w))"
)
_JOIN = r"(?:[-\u2013\u2014~\u301c\uff5e]|to|às|à|から|부터|至|إلى|до)"
_RANGE = re.compile(rf"{_CLOCK}\s*{_JOIN}\s*(?:午[前後]|오[전후]|[上下]午)?\s*{_CLOCK}", re.I)
_LINK = re.compile(r"\[([^\[\]\n]+)\]\(https?://[^()\s]+\)")
_FIELD_MARKUP = " \\#:*_<>"
_DIGIT = re.compile(r"\d")


def _terms(text: str) -> set[str]:
    return {w for w in script_words(fold(text)) if len(w) > 1 and w not in STOP}


def _label(text: str, query: str) -> bool:
    if len(text) > 64 or "\n" in text:
        return False
    label = fold(text).strip(_FIELD_MARKUP)
    if len(label.split()) > 5 or not any(c.isalpha() for c in label):
        return False
    if label == "telephone" and "phone" in query:
        label = "phone"
    if label not in query or not _terms(label):
        return False
    # CJK words can occur inside a continuous run. A spaced label such as "age"
    # cannot occur inside another query word such as "package".
    return has_unspaced(label) or bool(re.search(rf"(?<!\w){re.escape(label)}(?!\w)", query))


def related_hours_link(paragraph: str, previous: str, question: str) -> bool:
    """A link immediately after the schedule can be the only source for holiday hours."""
    link = _LINK.fullmatch(paragraph.strip())
    return bool(
        link and _RANGE.search(previous) and any(word in fold(link[1]) for word in _terms(question))
    )


def _schedule(page: tuple[Block, ...], i: int, query: str) -> int:
    block = page[i]
    if not _RANGE.search(block.text) or not (
        _label(block.text.partition("\n")[0], query)
        or (block.path and _label(block.path[-1].title, query))
    ):
        return i
    end = i + 1
    while end < len(page) and page[end].path == block.path and _RANGE.search(page[end].text):
        end += 1
    if end < len(page) and page[end].path == block.path and _LINK.fullmatch(page[end].text):
        end += 1
    return end


def _short_name(text: str) -> bool:
    # A street or square does not need a house number. Require a short, unadorned
    # name below the field on a page/section the question itself names.
    return (
        len(text) <= 76
        and len(text.split()) <= 7
        and text[:1].isalpha()
        and not re.search(r"[\n\[\]*|:!?。\uff01\uff1f]", text)
    )


def _field_value(page: tuple[Block, ...], i: int, query: str) -> bool:
    if i + 1 == len(page) or not _label(page[i].text, query):
        return False
    value = page[i + 1]
    if (
        value.path != page[i].path
        or value.kind != "prose"
        or not 0 < len(value.text) <= 140
        or is_list_item(value.text)
    ):
        return False
    # A second requested field after a short textual value also identifies a form,
    # e.g. a landmark or a street with no number immediately before the phone label.
    follows = i + 2 < len(page) and page[i + 2].path == value.path
    named_subject = _short_name(value.text) and any(
        _label(h.title, query) and fold(h.title) != fold(page[i].text) for h in value.path
    )
    return (
        bool(_DIGIT.search(value.text))
        or named_subject
        or (follows and _label(page[i + 2].text, query))
    )


def _fields(page: tuple[Block, ...], query: str) -> Iterator[tuple[int, int]]:
    i = 0
    while i < len(page):
        start = i
        block = page[i]
        i += 1
        if not block.text or block.kind != "prose":
            continue
        end = _schedule(page, start, query)
        if end > start:
            yield start, end
            i = end
        elif _field_value(page, start, query):
            yield start, i + 1
            i += 1
        elif (
            (start == 0 or page[start - 1].path != block.path)
            and block.path
            and _label(block.path[-1].title, query)
            and len(block.text) <= 50
            and (
                (
                    _DIGIT.search(block.text)
                    and (
                        re.fullmatch(r"[\d\s.,:/+%$£€¥()-]+", block.text)
                        or re.fullmatch(r"[^\n.!?]{0,25}\d{4}[^\n.!?]{0,25}", block.text)
                    )
                )
                or (
                    _short_name(block.text) and any(_label(h.title, query) for h in block.path[:-1])
                )
            )
        ):
            yield start, i


def _priced_table(block: Block, query: str, asked: set[str]) -> bool:
    if block.kind != "table" or not _DIGIT.search(block.text):
        return False
    lines = block.text.splitlines()
    if len(lines) < 3:
        return False
    labels = " ".join((*cells(lines[0]), *(h.title for h in block.path[-1:])))
    # Both a column/heading and a priced row must name something the question asks for.
    labels = fold(labels)
    if not any(w in labels for w in asked):
        return False
    for line in lines[2:]:
        row = cells(line)
        if len(row) >= 2 and _label(row[0], query) and shows_price(line):
            return True
    return False


def _joined(group: tuple[Block, ...]) -> Block:
    first = group[0]
    text = first.text + "".join(b.joiner + b.text for b in group[1:])
    return replace(first, text=text, source=text, source_word=0, words=sum(b.words for b in group))


def _records(page: tuple[Block, ...], indices: set[int]) -> Iterator[Block]:
    # The packer may try a shorter opening when other sources take room. A field
    # name and its value must not become separate fallback choices at that point.
    group: list[Block] = []
    for i in sorted(indices):
        block = page[i]
        if group and (
            i - 1 not in indices
            or group[-1].path != block.path
            or group[-1].kind != "prose"
            or block.kind != "prose"
        ):
            yield _joined(tuple(group)) if len(group) > 1 else group[0]
            group = []
        group.append(block)
    if group:
        yield _joined(tuple(group)) if len(group) > 1 else group[0]


def supplied_field(group: tuple[Block, ...], question: str) -> bool:
    """A field and its already supplied value can identify the subject of another request."""
    if len(group) != 1 or group[0].kind != "prose":
        return False
    label, sep, value = group[0].text.partition("\n\n")
    query = fold(question)
    if not sep or not _label(label, query) or not value or "\n" in value:
        return False
    phrase = fold(label).strip(_FIELD_MARKUP) + " " + fold(value).strip()
    return bool(re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", query))


def requested_fields(page: tuple[Block, ...], question: str, room: int) -> tuple[Block, ...]:
    """Prefer unambiguous, bounded field groups in the most subject-specific section."""
    if not page or room < 1:
        return ()
    query = fold(question)
    scopes: dict[tuple[Heading, ...], set[int]] = defaultdict(set)
    for start, end in _fields(page, query):
        path = page[start].path
        under_field = path and _label(path[-1].title, query) and not _label(page[start].text, query)
        scope = path[:-1] if under_field else path
        scopes[scope].update(range(start, end))
    asked = _terms(question)
    for i, block in enumerate(page):
        if len(block.text) <= room and _priced_table(block, query, asked):
            scopes[block.path].add(i)
    if not scopes:
        return ()
    # A matching field in a different branch of the outline is not evidence
    # for a branch named by the question, even when the named branch lacks it.
    named: dict[tuple[Heading, ...], set[Heading]] = defaultdict(set)
    for path in {b.path for b in page}:
        for depth, heading in enumerate(path):
            if _label(heading.title, query):
                named[path[:depth]].add(heading)
    picks = []
    question_words = set(tokens(question))
    for path, indices in scopes.items():
        if any(path[:i] in named and h not in named[path[:i]] for i, h in enumerate(path)):
            continue
        group = tuple(_records(page, indices))
        if len(assemble(group)[0]) <= room:
            context = set(tokens(" ".join(h.title for h in path)))
            fields = set(tokens(" ".join(b.text for b in group)))
            picks.append(((len(context & question_words), len(fields & question_words)), group))
    if not picks:
        return ()
    top = max(score for score, _ in picks)
    winners = [group for score, group in picks if score == top]
    return winners[0] if len(winners) == 1 else ()


def amount_lists(
    page: tuple[Block, ...], query: str, limit: int, *, money: bool
) -> Iterator[Block]:
    """Bind a colon lead-in to its priced list before filtering out non-monetary blocks."""
    query = fold(query)
    i = 0
    while i < len(page):
        intro = page[i]
        end = i + 1
        if intro.kind == "prose" and intro.text.rstrip("* ").endswith((":", "\uff1a")):
            while end < len(page) and page[end].path == intro.path and is_list_item(page[end].text):
                end += 1
        rows = page[i + 1 : end]
        named = money or (intro.path and _label(intro.path[-1].title, query))
        if (
            not rows
            or not named
            or not any(has_amount("money", b.text) or shows_price(b.text) for b in rows)
        ):
            yield intro
            i += 1
            continue
        if sum(len(b.text) + len(b.joiner) for b in rows) + len(intro.text) <= limit:
            yield _joined(page[i:end])
        else:
            # When only some rows fit, each still names its condition.
            label = Heading(
                -1 - intro.start,
                7,
                intro.text,
                intro.text,
                intro.word_start,
                intro.words,
                caption=True,
            )
            for row in rows:
                yield replace(row, path=(*row.path, label))
        i = end
