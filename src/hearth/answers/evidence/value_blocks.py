"""Keep a requested field with the values the author printed under it.

Match a label against the question in the page's own script. Adjacent digits, clock
ranges, table cells and lists provide the structure; no address format or translation
of every possible field name is required. Preserve the author's words and order.
"""

import re
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import replace

from hearth.answers.evidence.values import has_amount
from hearth.answers.passages.blocks import Block, Heading, assemble, is_list_item
from hearth.answers.passages.entries import headed_ranges
from hearth.answers.passages.table_headers import cells
from hearth.engine.extract.product.text_price import shows_price
from hearth.output.sections import strip_links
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
_NAVIGATION = re.compile(
    r"(?:(?:appendix [a-z]|\d+(?:\.\d+)*)[.:]?\s+)?"
    r"(?:(?:alphabetical |subject |general )?index|(?:table of )?contents|cross[- ]references"
    r"|(?:browse|look up) (?:a )?topics?)",
    re.I,
)
_NUMBER = r"\d+(?:\.\d+)*"
_SECTION_LABEL = r"(?:sections?\s+|chapters?\s+|§{1,2}\s*)"
_SEPARATOR = r"\s*(?:[,;\u2013-]|and)\s*"
_SECTION = re.compile(
    rf"(?:see(?: also)?\s+)?{_SECTION_LABEL}{_NUMBER}"
    rf"(?:{_SEPARATOR}(?:{_SECTION_LABEL})?{_NUMBER})*\.?",
    re.I,
)
_LOCATOR = re.compile(rf"{_NUMBER}(?:{_SEPARATOR}{_NUMBER})*")
_FRAGMENT_LINK = re.compile(r"\[[^\[\]\n]+\]\((?:https?://[^()\s#]+)?#[^()\s]+\)")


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


def _visible(text: str) -> str:
    return strip_links(text) if "](" in text else text


def _points_to_heading(text: str, targets: set[str], *, navigation: bool) -> bool:
    label = _visible(text).strip(" \t*_`").casefold()
    if "](" in text and not _FRAGMENT_LINK.sub("", text).strip(" \t*_,;"):
        return True
    if _LOCATOR.fullmatch(label):
        # A single count can equal a section number. A list of actual section
        # numbers, or a number in a contents listing, has additional context.
        numbers = re.findall(_NUMBER, label)
        return (navigation or len(numbers) > 1) and all(n in targets for n in numbers)
    return label in targets or bool(_SECTION.fullmatch(label))


def _cross_reference(page: tuple[Block, ...], i: int, targets: set[str], *, labelled: bool) -> bool:
    value = page[i]
    label = _visible(value.text).strip(" \t*_`").casefold()
    if label.startswith("see ") and _SECTION.fullmatch(label):
        return True
    explicit_value = labelled and "](" not in value.text
    if explicit_value and not (value.path and _NAVIGATION.fullmatch(value.path[-1].title)):
        return False
    navigation = any(_NAVIGATION.fullmatch(h.title) for h in value.path)
    neighbors = [
        page[j].text
        for j in (i - 2, i + 2)
        if 0 <= j < len(page) and page[j].path == value.path and page[j].kind == "prose"
    ]
    # A browse list can link to separate chapter URLs as well as local anchors.
    if (
        value.path
        and _NAVIGATION.fullmatch(value.path[-1].title)
        and not _DIGIT.search(label)
        and _LINK.fullmatch(value.text.strip(" \t*_"))
        and any(_LINK.fullmatch(text.strip(" \t*_")) for text in neighbors)
    ):
        return True
    # An unlabelled index repeats term/destination pairs. A single value can
    # legitimately share a title with another section of the same document.
    return _points_to_heading(value.text, targets, navigation=navigation) and (
        navigation or any(_points_to_heading(text, targets, navigation=False) for text in neighbors)
    )


def _text_field(
    page: tuple[Block, ...], i: int, title: str, targets: set[str]
) -> tuple[int, int] | None:
    # "Address: See the printed board" is weaker than the author's Address subsection.
    if title in targets:
        sections = [
            span
            for heading, span in headed_ranges(page).items()
            if heading.title.casefold() == title and page[span[0]].path == (*page[i].path, heading)
        ]
        if sections:
            return sections[0] if len(sections) == 1 else None
    return i, i + 2


def _field_value(
    page: tuple[Block, ...], i: int, query: str, targets: set[str]
) -> tuple[int, int] | None:
    if i + 1 == len(page) or not _label(page[i].text, query):
        return None
    value = page[i + 1]
    if (
        value.path != page[i].path
        or value.kind != "prose"
        or not 0 < len(value.text) <= 140
        or is_list_item(value.text)
    ):
        return None
    # A second requested field after a short textual value also identifies a form,
    # e.g. a landmark or a street with no number immediately before the phone label.
    follows = i + 2 < len(page) and page[i + 2].path == value.path
    named_subject = _short_name(value.text) and any(
        _label(h.title, query) and fold(h.title) != fold(page[i].text) for h in value.path
    )
    if _DIGIT.search(value.text) or named_subject or (follows and _label(page[i + 2].text, query)):
        return i, i + 2
    label = page[i].text
    if (
        label.rstrip("* ").endswith(":")
        and _short_name(value.text)
        and _terms(label) == _terms(query)
    ):
        return _text_field(page, i, fold(label).strip(_FIELD_MARKUP), targets)
    return None


def _fields(page: tuple[Block, ...], query: str, targets: set[str]) -> Iterator[tuple[int, int]]:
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
        elif span := _field_value(page, start, query, targets):
            # Index entries can look like short fields (RFC 9110's HTTP entry).
            paired = span[0] == start
            values = (i,) if paired else range(*span)
            labelled = paired and block.text.rstrip("* ").endswith(":")
            if any(
                page[j].text and not _cross_reference(page, j, targets, labelled=labelled)
                for j in values
            ):
                yield span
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
            and not _cross_reference(page, start, targets, labelled=False)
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
    paths = {b.path for b in page}
    titles = {h.title.casefold() for path in paths for h in path}
    targets = titles | {t.split()[0].rstrip(".") for t in titles if re.match(r"^\d+[.\d]*\s", t)}
    for start, end in _fields(page, query, targets):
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
    for path in paths:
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
