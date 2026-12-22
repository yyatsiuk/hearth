"""Recognize a named record among peers and a collection of matching document links."""

import re
from collections import defaultdict
from collections.abc import Callable, Iterator
from dataclasses import replace
from itertools import groupby, pairwise, zip_longest

from hearth.answers.passages.blocks import Block, Heading, assemble, without_captions
from hearth.answers.passages.budget import Budget, opening
from hearth.answers.passages.table_notes import with_table_notes
from hearth.engine.content import word_count
from hearth.engine.extract.product.text_price import amounts
from hearth.output.sections import strip_links
from hearth.reply_memo import per_reply, per_reply_by_identity
from hearth.text.markdown_cells import cells
from hearth.text.match_text import compatible
from hearth.text.words import STOP

_WORD = re.compile(r"[^\W_]+")
_STRONG = re.compile(r"\*\*([^*\n]+)\*\*")
_LIST_PREFIX = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
type Entry = tuple[str, int, int]
type Records = tuple[tuple[str, tuple[Block, ...]], ...]
type Family = tuple[list[Entry], list[Entry]]


def headed_ranges(
    page: tuple[Block, ...], *, include_list_headings: bool = False
) -> dict[Heading, tuple[int, int]]:
    """Where each heading's blocks start and end. The result is shared: do not change it."""
    return _ranges(tuple(page), include_list_headings)


@per_reply_by_identity
def _ranges(page: tuple[Block, ...], include_list_headings: bool) -> dict[Heading, tuple[int, int]]:
    bounds: dict[Heading, tuple[int, int]] = {}
    for i, block in enumerate(page):
        for h in block.path:
            if not h.table and (not h.caption or (include_list_headings and h.list_heading)):
                start, _ = bounds.get(h, (i, i))
                bounds[h] = start, i + 1
    return bounds


def _families(
    page: tuple[Block, ...], bounds: dict[Heading, tuple[int, int]]
) -> Iterator[list[Entry]]:
    siblings: dict[tuple[int, int], list[Entry]] = defaultdict(list)
    for h, (start, end) in bounds.items():
        path = page[start].path
        depth = path.index(h)
        parent = path[depth - 1].number if depth else 0
        siblings[parent, h.level].append((h.title, start, end))
    yield from siblings.values()
    # Definition lists with short addresses or numbers also use bold standalone labels.
    for _, run in groupby(enumerate(page), key=lambda item: item[1].path):
        labels = []
        end = 0
        for end, block in run:
            if block.kind == "prose" and (m := _STRONG.fullmatch(block.text.strip())):
                labels.append((end, m[1]))
        if len(labels) >= 2:
            yield [
                (name, i, j)
                for (i, name), (j, _) in pairwise([*labels, (end + 1, "")])
                if j > i + 1
            ]


def _name(text: str) -> str:
    return " ".join(_WORD.findall(compatible(text).casefold()))


# Preserve one complete option name when deciding which record a question names.
# A short option ("--output") does not name "--output-format", even if both have
# similar descriptions. Ordinary prose still uses the punctuation-free spelling.
_OPTION_NAME = (
    r"(?<![\w./+-])(?:--?[A-Za-z][\w-]*|[A-Za-z]\w*_[\w-]+)"
    r"(?:\.[\w-]+)*(?![\w/+-]|\.\w)"
)
_OPTION_OR_WORD = re.compile(_OPTION_NAME + r"|[^\W_]+")
_OPTION = re.compile(_OPTION_NAME)


def _entry_name(text: str) -> str:
    tokens = _OPTION_OR_WORD.findall(compatible(text).replace(r"\_", "_"))
    return " ".join(t if _OPTION.fullmatch(t) else t.casefold() for t in tokens)


def option_entries(page: tuple[Block, ...], query: str) -> tuple[tuple[int, ...], ...]:
    """Reserve the whole local entry for an option named exactly in the question."""
    names = set(_OPTION.findall(query))
    if not names:
        return ()
    matches: dict[str, list[tuple[int, ...]]] = defaultdict(list)
    for heading, (start, end) in headed_ranges(page).items():
        name = compatible(heading.title).replace(r"\_", "_").strip(" `")
        if name in names and end - start < len(page):
            matches[name].append(tuple(range(start, end)))
    # Two manuals can define the same option differently. Leave the choice to
    # context when its heading alone cannot identify the intended entry.
    return tuple(entries[0] for entries in matches.values() if len(entries) == 1)


def _fields(page: tuple[Block, ...], entry: Entry) -> set[str]:
    """Only a record's own field labels identify its template among siblings."""
    title, start, end = entry
    group = page[start:end]
    if _STRONG.fullmatch(group[0].text.strip()) and not any(
        h.title == title for h in group[0].path
    ):
        group = group[1:]
    else:
        group = tuple(b for b in group if b.path and b.path[-1].title == title)
    fields = set()
    for b in group:
        if b.kind == "code":
            continue
        first = without_captions(b.text.partition("\n")[0]).strip()
        # Navigation links can repeat under unrelated prose chapters.
        label = strip_links(first, keep_labels=False).partition(":")[0].strip()
        if any(c.isalnum() for c in label) and (
            b.kind == "table" or (len(label.split()) <= 8 and len(label) <= 80)
        ):
            fields.add(label.casefold())
    return fields


def _candidate_families(
    page: tuple[Block, ...],
    asked: str,
    bounds: dict[Heading, tuple[int, int]],
    spell: Callable[[str], str],
) -> Iterator[Family]:
    for peers in _families(page, bounds):
        if len(peers) < 2:
            continue
        named = [
            e
            for e in peers
            if (name := spell(e[0]))
            and not name.isdecimal()
            and name not in STOP
            and f" {name} " in asked
        ]
        if named:
            yield peers, named


def _shared_fields(page: tuple[Block, ...], family: Family) -> bool:
    peers, named = family
    fields = {entry: _fields(page, entry) for entry in peers}
    owners: dict[str, set[str]] = defaultdict(set)
    for entry, labels in fields.items():
        for label in labels:
            owners[label].add(entry[0])
    return any(len(owners[key]) > 1 for entry in named for key in fields[entry])


def _named_family(page: tuple[Block, ...], families: list[Family], query: str) -> Family | None:
    if len(families) <= 1:
        return families[0] if families and _shared_fields(page, families[0]) else None
    names = [{_name(e[0]) for e in named} for _, named in families]
    # A repeated field heading ("Parameters:" under each method) is not itself
    # an entry. At least one family must exhibit the repeated record template.
    record_names = {
        title
        for family, titles in zip(families, names, strict=True)
        if _shared_fields(page, family)
        for title in titles
    }
    asked = _terms(query)
    options = []
    for family, titles in zip(families, names, strict=True):
        # An incidental FAQ heading cannot compete with a directory. A label that
        # repeats under different owners (December in yearly calendars) can.
        if titles.isdisjoint(record_names):
            continue
        title, start, _ = family[1][0]
        path = page[start].path
        if path and path[-1].title == title:
            path = path[:-1]
        owner = _terms(" ".join(h.title for h in path)) & asked
        options.append((family, titles, owner))
    if not options:
        return None
    all_names = set.union(*(titles for _, titles, _ in options))
    all_owners = set.union(*(owner for _, _, owner in options))
    # Only a group covering all named entries and all distinguishing owner words
    # can answer alone. A tie stays with the general passage selector.
    best = [f for f, titles, owner in options if titles == all_names and owner == all_owners]
    return best[0] if len(best) == 1 else None


def record_spelling(query: str) -> Callable[[str], str]:
    return _entry_name if _OPTION.search(query) else _name


def named_ranges(
    page: tuple[Block, ...], query: str, bounds: dict[Heading, tuple[int, int]]
) -> list[Entry]:
    spell = record_spelling(query)
    families = list(_candidate_families(page, f" {spell(query)} ", bounds, spell))
    family = _named_family(page, families, query)
    if family is None:
        return []
    peers, named = family
    if len(named) == len(peers):
        return []
    # Overlapping model names ("Pico", "Pico 2") need the model-specific resolver.
    titles = {_name(e[0]) for e in named}
    if any(a != b and f" {a} " in f" {b} " for a in titles for b in titles):
        return []
    return named


def entry_answer(page: tuple[Block, ...], named: list[Entry], limit: int) -> tuple[Block, ...]:
    if not named:
        return ()
    found = tuple(block for _, start, end in named for block in page[start:end])
    if len(named) == 1 or len(assemble(found)[0]) <= limit:
        return found
    # When several named records cannot all fit, quote each one's opening
    # before spending the remaining room on continuations of those records.
    budget = Budget(page, limit)
    for indices in zip_longest(*(range(start, end) for _, start, end in named)):
        for index in indices:
            if index is not None:
                budget.add(index)
    return tuple(page[i] for i in budget.chosen)


def _own_span(name: str, group: tuple[Block, ...]) -> range:
    # A broad heading can own a directory of individually labelled records.
    for block in group:
        if (label := _STRONG.fullmatch(block.text)) and label[1] != name:
            return range(group[0].start, block.start)
    return range(group[0].start, group[-1].start + len(group[-1].text))


def record_subject(
    page: tuple[Block, ...], records: Records, query: str
) -> Callable[[Block, str], bool]:
    spell = record_spelling(query)
    names = {spell(name) for name, _ in records}
    bounds = [_own_span(name, group) for name, group in records]
    starts = {group[0].start for _, group in records}
    other_owners = [
        range(page[i].start, page[j - 1].start + len(page[j - 1].text))
        for peers in _families(page, headed_ranges(page))
        for name, i, j in peers
        if spell(name) in names and page[i].start not in starts
    ]

    def matches(block: Block, text: str) -> bool:
        if any(block.start in span for span in bounds):
            return True
        if any(block.start in span for span in other_owners):
            return False
        plain = f" {spell(strip_links(text))} "
        return any(f" {name} " in plain for name in names)

    return matches


def _terms(text: str) -> set[str]:
    # "download" in the query and "Downloads" on the section denote the same action.
    return {
        w.removesuffix("s") if w.isascii() and len(w) > 3 else w
        for w in _name(text).split()
        if w not in STOP
    }


def _link_labels(block: Block) -> tuple[str, ...]:
    return _labels_in(block.text) if block.kind == "prose" and "](" in block.text else ()


@per_reply
def _labels_in(text: str) -> tuple[str, ...]:
    """The labels of the lines that are nothing but links."""
    lines = (_LIST_PREFIX.sub("", raw).strip() for raw in text.splitlines())
    return tuple(
        strip_links(line)
        for line in lines
        if line.startswith("[")
        and "](" in line
        and not strip_links(line, keep_labels=False).strip()
    )


def _document_links(
    page: tuple[Block, ...], query: str, bounds: dict[Heading, tuple[int, int]], limit: int
) -> tuple[Block, ...]:
    asked = _terms(query)
    if len(asked) < 2:
        return ()
    candidates = []
    for h, (start, end) in bounds.items():
        title = _terms(h.title) & asked
        if not any("](" in b.text for b in page[start:end]):
            continue
        # Only the section's own links can name its documents. An ancestor's title
        # cannot claim its children's answers, nor can a destination vote for its label.
        direct = tuple(b for b in page[start:end] if b.path[-1] == h)
        matches = [
            (i, _terms(label) & asked)
            for i, block in enumerate(direct)
            for label in _link_labels(block)
        ]
        if not matches:
            continue
        best = max(len(hit) for _, hit in matches)
        if (
            best < 2
            or not (title or len(matches) > 1)
            or not any(title | hit == asked for _, hit in matches)
        ):
            continue
        if len(opening(direct, limit)) < len(direct):
            # When introductory prose would displace the links, reserve the strongest
            # matching labels first; the budget renders them in their original order.
            budget = Budget(direct, limit)
            for i, hit in sorted(matches, key=lambda pair: -len(pair[1])):
                if hit:
                    budget.add(i)
            direct = tuple(direct[i] for i in budget.chosen)
        if direct:
            candidates.append(((best, len(title)), direct))
    if not candidates:
        return ()
    score = max(s for s, _ in candidates)
    best_groups = [g for s, g in candidates if s == score]
    return best_groups[0] if len(best_groups) == 1 else ()


def _named_prices(page: tuple[Block, ...], query: str) -> tuple[Block, ...]:
    """A headerless price list has a real entry even above its Markdown rule."""
    asked = f" {_name(query)} "
    terms = _terms(query)
    result = []
    for b in page:
        if b.kind != "table" or not b.path or not (_terms(b.path[-1].title) & terms):
            continue
        lines = b.text.splitlines()
        if len(lines) < 3:
            continue
        records = [lines[0], *lines[2:]]
        parsed = [cells(line) for line in records]
        if not all(len(pair) == 2 and amounts(pair[1]) for pair in parsed):
            continue
        selected = [
            line
            for line, pair in zip(records, parsed, strict=True)
            if (name := _name(pair[0])) and f" {name} " in asked
        ]
        if selected:
            text = "\n".join((selected[0], lines[1], *selected[1:]))
            result.append(
                replace(
                    b,
                    text=text,
                    words=word_count(text),
                    source_end_word=b.word_start + b.words,
                    omitted_records=len(records) - len(selected),
                )
            )
    return tuple(result)


def _named_entries(
    page: tuple[Block, ...], query: str, bounds: dict[Heading, tuple[int, int]], limit: int
) -> tuple[Block, ...]:
    """Look up a named record and its fitting blocks in one step."""
    return entry_answer(page, named_ranges(page, query, bounds), limit)


def linked_or_priced_entries(
    page: tuple[Block, ...], query: str, bounds: dict[Heading, tuple[int, int]], limit: int
) -> tuple[Block, ...]:
    return _document_links(page, query, bounds, limit) or with_table_notes(
        page, _named_prices(page, query), limit
    )
