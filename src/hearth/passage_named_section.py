"""Recognize a section by the words that distinguish it from its peers on this page."""

import re
from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from itertools import groupby, pairwise, takewhile

from hearth.match_text import compatible
from hearth.passage_blocks import Block, is_list_item
from hearth.passage_budget import Budget, opening
from hearth.passage_definitions import definitions
from hearth.passage_entries import headed_ranges
from hearth.passage_literal import text_read
from hearth.passage_question_words import content_query
from hearth.passage_ranking import competing_passages, rank
from hearth.reference_names import signature_names
from hearth.search.words import STOP

_WORD = re.compile(r"\d+(?:\.\d+)+|[^\W\d][\w]*(?:[.+-][\w]+)*|\d+", re.UNICODE)
_NUMBERING = re.compile(r"^\s*\d+(?:\.\d+)*[.)]\s*")
_CODE_NAME = re.compile(r"[a-z][A-Z]|\w_\w")
_VERSION = r"v?\d+(?:\.\d+)+"
_FROM_VERSION = re.compile(rf"\bfrom\s+(?:version\s+)?{_VERSION}\b", re.I)
_API_FIELDS = {
    "argument",
    "arguments",
    "exceptions",
    "parameter",
    "parameters",
    "return",
    "returns",
    "signature",
    "throws",
    "type",
}
_STOP = STOP | {"does", "which", "show", "find", "give"}
_HOW = re.compile(r"^how (?:to|(?:do|can|should) (?:i|we|you)) ([a-z]+)\b", re.ASCII | re.I)


@dataclass(frozen=True, slots=True)
class _Section:
    title: str
    start: int
    end: int
    item: bool = False


def _words(text: str) -> set[str]:
    return set(_WORD.findall(text_read(text).replace(r"\_", "_").casefold())) - _STOP


def _sections(page: tuple[Block, ...]) -> Iterator[_Section]:
    for h, (start, end) in headed_ranges(page, include_list_headings=True).items():
        if h.list_heading or end - start < len(page):  # the page title names no passage within it
            yield _Section(h.title, start, end, item=h.list_heading)

    for label, start, end in definitions(page):
        yield _Section(label, start, end, item=page[start].text.strip().startswith("**`"))


def _distinctive(
    page: tuple[Block, ...], sections: list[_Section], titles: list[set[str]], asked: set[str]
) -> set[str]:
    # Count a word once per local section, including its heading. Only sections with a
    # query word can distinguish one of its terms from the others (e.g. "methods").
    outside: set[str] = set()
    scopes: dict[_Section, set[str]] = defaultdict(set)
    hits = [t & asked for t in titles]
    for s, title in zip(sections, hits, strict=True):
        scopes[s].update(title)
    # Direct text votes for its closest section, never once for every ancestor.
    owners = sorted(sections, key=lambda s: (s.start, -s.end))
    pending = iter(owners)
    following = next(pending, None)
    stack: list[_Section] = []
    for i, b in enumerate(page):
        while stack and stack[-1].end <= i:
            stack.pop()
        while following and following.start == i:
            stack.append(following)
            following = next(pending, None)
        # An introduction before the first local heading can hold the requested fact.
        # A word found only there also distinguishes its subject from the headings.
        words = scopes[stack[-1]] if stack else outside
        words.update(asked & _words(b.text))
    counts = Counter(w for terms in scopes.values() for w in terms)
    rarest = min(counts.values(), default=0)
    # A word in the title over the entire page cannot distinguish a subsection.
    shared = set(page[0].path).intersection(page[-1].path)
    general = {w for h in shared for w in _words(h.title)}
    local = {w for w, n in counts.items() if n * 2 <= len(sections) and n <= 2 * rarest}
    return (local | outside.difference(counts)) - general


def _procedure_query(query: str, names: list[str]) -> str:
    """An English how-to can ask in the infinitive for a heading written in the gerund."""
    match = _HOW.match(query.strip().lower())
    if not match:
        return query
    verb = match[1]
    rest = query.strip()[match.end() :]
    # Only the leading action changes. Keep every other content word in the title,
    # so an incidental option or a different object cannot claim the procedure.
    forms = {verb, verb + "ing"}
    if verb.endswith("ie"):
        forms.add(verb[:-2] + "ying")
    elif verb.endswith("e"):
        forms.add(verb[:-1] + "ing")
    elif re.search(r"[^aeiou][aeiou][bcdfgklmnprstz]$", verb):
        forms.add(verb + verb[-1] + "ing")

    def objects(phrase: str) -> list[str]:
        return [
            w for w in _WORD.findall(text_read(phrase).casefold()) if w not in ("a", "an", "the")
        ]

    requested = objects(rest)
    matches = {
        word
        for title in names
        if (first := re.match(r"([a-z]+)\b", title, re.ASCII | re.I))
        and (word := first[1].lower()) in forms
        and objects(title[first.end() :]) == requested
    }
    return matches.pop() + rest if len(matches) == 1 else query


def _procedure_blocks(group: tuple[Block, ...], title: str, limit: int) -> tuple[Block, ...]:
    """Keep the action's first complete example when setup would consume the budget."""
    fences = [i for i, b in enumerate(group) if b.kind == "code"]
    if not fences:
        return group
    action = _WORD.findall(_NUMBERING.sub("", compatible(title)).casefold())

    def leading_words(i: int) -> int:
        # A child can repeat the action ("Winding up to the mark") after a setup
        # chapter ("Checking the reel"). The fence's own heading identifies its role.
        heading = group[i].path[-1].title if group[i].path else ""
        words = _WORD.findall(_NUMBERING.sub("", compatible(heading)).casefold())
        for k, (a, b) in enumerate(zip(action, words, strict=False)):
            if a != b:
                return k
        return min(len(action), len(words))

    index = max(fences, key=leading_words)
    example = group[index]
    if example in opening(group, limit):
        return group
    if leading_words(index):
        owner = example.path[-1]
        group = tuple(b for b in group if owner in b.path)
        index = group.index(example)
        if example in opening(group, limit):
            return group
    budget = Budget(group, limit)
    start = index
    if index and group[index - 1].path == example.path and group[index - 1].text.endswith(":"):
        start -= 1
    if not budget.add(*range(start, index + 1)) and not budget.add(index):
        return group
    for i in range(start):
        if not budget.add(i):
            break
    return tuple(group[i] for i in budget.chosen)


_SIGNATURE = re.compile(r"^\*\*(?:(?:async|class) )?`?(\w+(?:\.\w+)+)\(")
_OPENING_CHARS = 1100  # One opening paragraph, with room for its example or short list.


def _signatures(page: tuple[Block, ...]) -> Iterator[_Section]:
    """A bold API signature may contain emphasis inside its parameter list."""
    for _, group in groupby(enumerate(page), key=lambda pair: pair[1].path):
        entries = []
        end = 0
        for end, block in group:
            if block.kind == "prose" and (m := _SIGNATURE.match(block.text)):
                entries.append((end, m[1]))
        for (i, name), (j, _) in pairwise([*entries, (end + 1, "")]):
            if i + 1 < j:
                yield _Section(name, i, j, item=True)


def _entry_intro(page: tuple[Block, ...], section: _Section, limit: int) -> tuple[Block, ...]:
    path = page[section.start].path
    scope = page[section.start : min(section.end, section.start + 40)]
    direct = tuple(takewhile(lambda b: b.path == path, scope))
    intro = opening(direct, min(limit, _OPENING_CHARS))
    # A statement introducing a list is complete after its items. Further prose
    # can address unrelated details of the same release.
    for i in range(1, len(intro)):
        if is_list_item(intro[i - 1].text) and not is_list_item(intro[i].text):
            return intro[:i]
    return intro


def _entry_passage(
    page: tuple[Block, ...], section: _Section, question: str, detail: set[str], limit: int
) -> tuple[Block, ...]:
    """A question about one named entry can concern a detail well below its introduction."""
    intro = _entry_intro(page, section, limit)
    group = page[section.start : section.end]
    ranked, evidence = rank(group, question, limit, {}, focused=True)
    if not ranked:
        return intro
    # Two comparably good passages can explain the same release, first in highlights
    # and later in a change log. Keep the earlier passage if it covers as much.
    floor = 0.9 * ranked[0].score
    best = min(
        (c for c in ranked if c.score >= floor),
        key=lambda c: (-len(detail.intersection(c.terms)), c.start),
    )
    intro_hits = {w for terms in evidence.body[: len(intro)] for w in terms}
    if len(detail.intersection(best.terms)) <= len(detail & intro_hits):
        return intro
    budget = Budget(group, limit)
    if not budget.add(*best.unit.indices):
        return intro
    # A signature labels this portion of an API reference; an example introduced
    # directly after the answer shows how the rule works.
    if section.item:
        budget.add(0)
    end = best.unit.indices[-1] + 1
    if end + 1 < len(group) and group[end].text.endswith(":") and group[end + 1].kind == "code":
        budget.add(end, end + 1)
    return tuple(group[i] for i in budget.chosen)


def _named_opening(
    page: tuple[Block, ...], sections: list[_Section], query: str, asked: set[str], limit: int
) -> tuple[Block, ...]:
    """The title locates the entry and the opening supplies the other words of the question."""
    candidates = []
    if any("." in w and w[0].isalpha() for w in asked):
        sections = [*sections, *_signatures(page)]
    for section in sections:
        name = _words(section.title)
        named = name & asked
        if not named:
            continue
        block = page[section.start]
        owner = set().union(*(_words(h.title) for h in block.path if h.title != section.title))
        # A version, qualified name or hyphenated term in the title is a local
        # identifier. A whole title plus its parent ("CLI changes" of "jq 1.7.1")
        # identifies its section too. An ordinary word in a heading is too vague.
        identifier = len(name) <= 3 and any(re.search(r"[._-]", w) for w in named)
        owner_ids = {w for w in owner & asked if re.search(r"[._-]", w)}
        whole_title = len(name) >= 2 and name <= asked and bool(owner_ids - name)
        if not (identifier or whole_title):
            continue
        detail = asked - named - owner
        intro = (
            _entry_passage(page, section, query, detail, limit)
            if detail and (section.item or (len(name) == 1 and name == named))
            else _entry_intro(page, section, limit)
        )
        if not intro:
            continue
        body = {w for b in intro for w in _words(b.text)}
        details = detail & body
        if not whole_title and not details:
            continue
        # Tied headings with the same queried version can occur under different
        # owners. Only use a heading if its name, context and opening break the tie.
        score = (len(asked & (named | owner | body)), len(named), len(details))
        candidates.append((score, intro))
    if not candidates:
        return ()
    best = max(s for s, _ in candidates)
    winners = [group for s, group in candidates if s == best]
    return winners[0] if len(winners) == 1 else ()


def _numbered(
    page: tuple[Block, ...], sections: list[_Section], asked: set[str]
) -> tuple[Block, ...]:
    # A section number together with its full title identifies a single rule even
    # when the rest of the query occurs throughout the manual. Preserve both keys.
    numbered = [
        section
        for section in sections
        if (m := re.match(r"^(\d+(?:\.\d+)*)[.)]\s*([^\W\d_].*)$", section.title))
        and m[1] in asked
        and _words(m[2]) <= asked
    ]
    if len(numbered) == 1:
        section = numbered[0]
        return page[section.start : section.end]
    return ()


def _named_definition(
    page: tuple[Block, ...], sections: list[_Section], query: str, limit: int
) -> tuple[Block, ...]:
    # A signature names the callable before its argument list. Argument names alone
    # cannot identify it, and two definitions with the same short name are ambiguous.
    words = set(re.findall(r"(?:--?)?\w+(?:(?:[.-]|::)\w+)*", query.casefold()))
    found = [s for s in sections if not words.isdisjoint(signature_names(s.title))]
    if len(found) != 1:
        return ()
    section = found[0]
    group = page[section.start : section.end]
    if competing_passages(page, opening(group, limit), query, limit):
        return ()
    detail = (
        _words(content_query(query)) - _words(section.title) - set(signature_names(section.title))
    )
    if detail - _API_FIELDS and sum(len(b.text) for b in group) > _OPENING_CHARS:
        # New captures carry the signature as a heading, older ones as a bold line.
        # Both scope a question about a parameter to the passage that explains it.
        return _entry_passage(page, section, query, detail, limit)
    return group


def named_section(
    page: tuple[Block, ...], query: str, limit: int, *, exact: bool = False
) -> tuple[Block, ...]:
    """The uniquely best named subtree, with nested entries, in their original order."""
    sections = list(_sections(page))
    if group := _named_definition(page, sections, query, limit):
        return group
    names = [_NUMBERING.sub("", compatible(s.title)) for s in sections]
    procedure = _procedure_query(query, names)
    procedural = procedure != query
    query = procedure
    asked = _words(query)
    located = _numbered(page, sections, asked) or (
        _named_opening(page, sections, query, asked, limit) if not exact else ()
    )
    if located:
        return located
    titles = [_words(name) for name in names]
    hits = [t & asked for t in titles]
    if (
        not any(hits)
        or (exact and asked not in titles)
        or not (distinctive := _distinctive(page, sections, titles, asked))
    ):
        return ()
    scored = []
    for s, title, found in zip(sections, titles, hits, strict=True):
        rare = distinctive & found
        if not rare or (exact and title != asked):
            continue
        # A fully named multi-word title can also identify the target when the question
        # gives extra context, such as the version one is upgrading from. A complete
        # code identifier is a name even when the question also asks for its fields.
        code = bool(title <= asked and (s.item or _CODE_NAME.search(s.title)))
        complete = bool(title <= asked and len(title) >= 2)
        if not (distinctive <= found or code or (complete and len(rare) >= 2)):
            continue
        scored.append(((code, len(rare), title <= asked, len(found), -len(title)), s))
    best = max((score for score, _ in scored), default=None)
    winners = [s for score, s in scored if score == best]
    if best is None or len(winners) != 1:
        return ()
    section = winners[0]
    group = page[section.start : section.end]
    title = _words(_NUMBERING.sub("", section.title))
    if title == asked or (best[0] and asked - title <= _API_FIELDS):
        # A signature request names fields of this item. An index can echo all of them.
        return _procedure_blocks(group, section.title, limit) if procedural else group
    # When the full title names a release, the version being upgraded from is context.
    if title <= asked and any(re.fullmatch(_VERSION, w) for w in title):
        query = _FROM_VERSION.sub("", query)
    # A question can mention an option while asking how to do something elsewhere.
    # Only the words in the opening that fits can support choosing it over that prose.
    return () if competing_passages(page, opening(group, limit), query, limit) else group
