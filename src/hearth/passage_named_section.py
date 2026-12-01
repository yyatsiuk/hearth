"""Recognize a section by the words that distinguish it from its peers on this page."""

import re
from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import dataclass

from hearth.match_text import compatible
from hearth.passage_blocks import Block, Heading
from hearth.passage_budget import Budget, opening
from hearth.passage_definitions import definitions
from hearth.passage_literal import text_read
from hearth.passage_ranking import competing_passages
from hearth.search.words import STOP

_WORD = re.compile(r"\d+(?:\.\d+)+|[^\W\d][\w]*(?:[.+-][\w]+)*|\d+", re.UNICODE)
_NUMBERING = re.compile(r"^\s*\d+(?:\.\d+)*[.)]\s*")
_ITEM = re.compile(r"^( *)(?:[-+*]|\d+[.)])\s+#{1,6}\s+(.+)$")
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
    bounds: dict[Heading, tuple[int, int]] = {}
    for i, block in enumerate(page):
        for h in block.path:
            if not h.table and not h.caption:
                start, _ = bounds.get(h, (i, i))
                bounds[h] = start, i + 1
    for h, (start, end) in bounds.items():
        if end - start < len(page):  # the page title identifies no passage within it
            yield _Section(h.title, start, end)

    # A documentation list can contain a Markdown heading on each bullet. Its fields
    # are indented beneath it and end at the next sibling or the enclosing section.
    for i, block in enumerate(page):
        if block.kind != "prose" or not (m := _ITEM.fullmatch(block.text)):
            continue
        end = i + 1
        while end < len(page) and page[end].path == block.path:
            text = page[end].text
            if len(text) - len(text.lstrip(" ")) <= len(m[1]):
                break
            end += 1
        if end > i + 1:
            yield _Section(m[2], i, end, item=True)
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


def named_section(
    page: tuple[Block, ...], query: str, limit: int, *, exact: bool = False
) -> tuple[Block, ...]:
    """The uniquely best named subtree, with nested entries, in their original order."""
    sections = list(_sections(page))
    names = [_NUMBERING.sub("", compatible(s.title)) for s in sections]
    procedure = _procedure_query(query, names)
    procedural = procedure != query
    query = procedure
    asked = _words(query)
    titles = [_words(name) for name in names]
    hits = [t & asked for t in titles]
    if not any(hits) or (exact and asked not in titles):
        return ()
    distinctive = _distinctive(page, sections, titles, asked)
    if not distinctive:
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
    if not scored:
        return ()
    best = max(score for score, _ in scored)
    winners = [s for score, s in scored if score == best]
    if len(winners) != 1:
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
