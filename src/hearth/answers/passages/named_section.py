"""Recognize a section by the words that distinguish it from its peers on this page."""

import re
from collections import Counter, defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from hearth.answers.passages.blocks import Block
from hearth.answers.passages.budget import Budget, opening
from hearth.answers.passages.definitions import definitions
from hearth.answers.passages.entries import headed_ranges
from hearth.answers.passages.literal import text_read
from hearth.answers.passages.ranking import competing_passages
from hearth.answers.passages.spelling import (
    grouped_digits,
    has_attached_number,
    separate_scripts,
    substring_word,
)
from hearth.reply_memo import per_reply, per_reply_by_identity
from hearth.text.match_text import compatible
from hearth.text.reference_names import signature_names
from hearth.text.words import STOP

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


def _plain_words(text: str) -> tuple[str, frozenset[str]]:
    plain = text_read(text).replace(r"\_", "_").casefold()
    return plain, frozenset(_WORD.findall(plain)) - _STOP


def _words(text: str, asked: set[str] | None = None) -> set[str]:
    plain, found = _plain_words(text)
    words = set(found)
    if asked and (spaced := separate_scripts(plain)) != plain:
        # Keep complete mixed names; a Latin word in a heading can also name this section.
        words.update(
            w for w in _WORD.findall(grouped_digits(spaced)) if w in asked and not substring_word(w)
        )
    return words


def _sections(page: tuple[Block, ...]) -> Iterator[_Section]:
    for h, (start, end) in headed_ranges(page, include_list_headings=True).items():
        if h.list_heading or end - start < len(page):  # the page title names no passage within it
            yield _Section(h.title, start, end, item=h.list_heading)

    for label, start, end in definitions(page):
        yield _Section(label, start, end, item=page[start].text.strip().startswith("**`"))


def _distinctive(
    page: tuple[Block, ...],
    sections: list[_Section],
    titles: Sequence[frozenset[str]],
    asked: set[str],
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
        words.update(asked & _words(b.text, asked))
    counts = Counter(w for terms in scopes.values() for w in terms)
    rarest = min(counts.values(), default=0)
    # A word in the title over the entire page cannot distinguish a subsection.
    shared = set(page[0].path).intersection(page[-1].path)
    general = {w for h in shared for w in _words(h.title, asked)}
    local = {w for w, n in counts.items() if n * 2 <= len(sections) and n <= 2 * rarest}
    return (local | outside.difference(counts)) - general


@per_reply_by_identity
def _outline(page: tuple[Block, ...]) -> tuple[tuple[_Section, ...], tuple[str, ...]]:
    """The page's nameable sections and their titles without numbering."""
    sections = tuple(_sections(page))
    return sections, tuple(_NUMBERING.sub("", compatible(s.title)) for s in sections)


@per_reply
def _titled(names: tuple[str, ...], asked: frozenset[str]) -> tuple[frozenset[str], ...]:
    """The words of each section name, split once for one question."""
    return tuple(frozenset(_words(name, set(asked))) for name in names)


@per_reply_by_identity
def _distinctive_words(page: tuple[Block, ...], asked: frozenset[str]) -> frozenset[str]:
    sections, names = _outline(page)
    return frozenset(_distinctive(page, list(sections), _titled(names, asked), set(asked)))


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


def _definition_names(
    page: tuple[Block, ...], section: _Section, methods: set[str]
) -> tuple[str, ...]:
    names = signature_names(section.title)
    if not methods.intersection(names):
        return names
    path = page[section.start].path
    if len(path) < 2 or path[-1].title != section.title:
        return names
    parent = path[-2].title
    if parent.lstrip("`").startswith("class ") and "." not in names[0]:
        # A manual can print method() under class Owner instead of writing Owner.method().
        return (*names, *(f"{owner}.{names[0]}" for owner in signature_names(parent)))
    owner, dot, method = names[0].rpartition(".")
    if dot:
        # A common operation can be declared on a family whose heading lists the types
        # it covers, e.g. Sequence Types — `list`, `tuple` above sequence.index().
        for heading in reversed(path[:-1]):
            family = re.sub(r"`[^`]*`", "", heading.title)
            if re.search(rf"(?<!\w){re.escape(owner)}(?!\w)", family, re.I):
                members = re.findall(r"`([^\W\d]\w*)`", heading.title)
                if members:
                    return (*names, *(f"{member.casefold()}.{method}" for member in members))
    return names


def _mentioning(page: tuple[Block, ...], name: str) -> tuple[Block, ...]:
    mention = re.compile(rf"(?<![\w.]){re.escape(name)}(?!\w|\.\w)", re.I)
    headings = {h for b in page for h in b.path if mention.search(h.title)}
    return tuple(b for b in page if not headings.isdisjoint(b.path) or mention.search(b.text))


def _named_definition(
    page: tuple[Block, ...], sections: list[_Section], query: str, limit: int
) -> tuple[Block, ...]:
    # A signature names the callable before its argument list. Argument names alone
    # cannot identify it, and two definitions with the same short name are ambiguous.
    words = set(re.findall(r"(?:--?)?\w+(?:(?:[.-]|::)\w+)*", query.casefold()))
    qualified = {w for w in words if re.fullmatch(r"[^\W\d]\w*(?:(?:\.|::)[^\W\d]\w*)+", w)}
    methods = {w.rpartition(".")[2] for w in qualified}
    found = [
        (s, matched)
        for s in sections
        if (matched := words.intersection(_definition_names(page, s, methods)))
    ]
    if len(found) != 1:
        return ()
    section, matched = found[0]
    group = page[section.start : section.end]
    competition = page
    if len(qualified) == 1 and qualified <= matched:
        # Generic question words in another API's prose cannot displace the explicitly
        # named callable. Its uses elsewhere can still answer a more specific question.
        competition = _mentioning(page, next(iter(qualified)))
    return () if competing_passages(competition, opening(group, limit), query, limit) else group


# These requests spell the entry name as a phrase. An index row repeating the name
# can identify the entry, but the definition is printed under its own heading.
_DEFINITION = re.compile(
    r"what does (.+?) mean|what is the (?:meaning|definition) of (.+?)"
    r"|(?:what|which) [^?!.]+ of ([\w]+(?:-[\w]+)+)",
    re.I,
)


def _asked_definition(
    page: tuple[Block, ...], sections: list[_Section], names: list[str], query: str, limit: int
) -> tuple[Block, ...]:
    if definition := _DEFINITION.fullmatch(query.strip().rstrip("?.!")):
        term = next(part for part in definition.groups() if part is not None).casefold()
        entries = [s for s, name in zip(sections, names, strict=True) if name.casefold() == term]
        if len(entries) == 1:
            group = page[entries[0].start : entries[0].end]
            # A named field's limits or other properties can be specified elsewhere.
            if not definition[3] or not competing_passages(
                _mentioning(page, term), opening(group, limit), query, limit
            ):
                return group
    return ()


def named_section(
    page: tuple[Block, ...], query: str, limit: int, *, exact: bool = False
) -> tuple[Block, ...]:
    """The uniquely best named subtree, with nested entries, in their original order."""
    nameable, headings = _outline(page)
    sections, names = list(nameable), list(headings)
    group = _named_definition(page, sections, query, limit) or _asked_definition(
        page, sections, names, query, limit
    )
    if group:
        return group
    procedure = _procedure_query(query, names)
    procedural = procedure != query
    query = procedure
    # Compare the complete figure in a heading such as "手数料1,280円".
    digits = grouped_digits(query)
    asked = _words(digits if digits != query and any(map(has_attached_number, names)) else query)
    titles = _titled(headings, frozenset(asked))
    hits = [t & asked for t in titles]
    if (
        not any(hits)
        or (exact and asked not in titles)
        or not (distinctive := _distinctive_words(page, frozenset(asked)))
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
    if not scored:
        return ()
    best = max(score for score, _ in scored)
    winners = [s for score, s in scored if score == best]
    if len(winners) != 1:
        return ()
    section = winners[0]
    group = page[section.start : section.end]
    title = frozenset(_words(_NUMBERING.sub("", section.title), asked))
    if title == asked or (best[0] and asked - title <= _API_FIELDS):
        # A signature request names fields of this item. An index can echo all of them.
        return _procedure_blocks(group, section.title, limit) if procedural else group
    # When the full title names a release, the version being upgraded from is context.
    if title <= asked and any(re.fullmatch(_VERSION, w) for w in title):
        query = _FROM_VERSION.sub("", query)
    # A question can mention an option while asking how to do something elsewhere.
    # Only the words in the opening that fits can support choosing it over that prose.
    return () if competing_passages(page, opening(group, limit), query, limit) else group
