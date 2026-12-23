"""The words of a statement of the reader's own place, and of a place a widget shows.

A shop answers pickup, stock and delivery for a store or a ZIP it chose, from the network
address or the account's saved place, and says which: "Pickup at Springfield Mall", "Only 2
left at Springfield Mall", "Pickup from Springfield Mall", "Ship to 00000". The place is the
run of capitalised words and postal codes right after such a lead; the words before and after
it stay. Shapes measured on Target, Walmart and Best Buy public pages on 2026-11-26.
"""

import re
from collections.abc import Iterator
from dataclasses import dataclass
from enum import Enum

OWN_PLACE = "[the reader's own place is withheld]"
OWN_STORE = "[the reader's own store is withheld]"
SAVED_PLACE = "[the account's saved delivery location is withheld]"
MARKERS = (OWN_PLACE, OWN_STORE, SAVED_PLACE)

# A widget line is short: Target's pickup line is under 40 characters.
LINE_LIMIT = 100
_MAX_WORDS = 8


class Kind(Enum):
    STORE = "store"
    PLACE = "place"


@dataclass(frozen=True)
class Span:
    start: int
    end: int
    kind: Kind


@dataclass(frozen=True)
class _Lead:
    pattern: re.Pattern[str]
    kind: Kind
    postal: bool = False  # the place must hold a postal code


_AVAILABLE = (
    r"pick\s?-?up|pick\s+it\s+up|ready|available|unavailable|stock|sold\s+out|left"
    r"|drive\s?-?up|curbside"
)
_LEADS = (
    _Lead(
        re.compile(rf"\b(?:{_AVAILABLE})\b[^.!?]{{0,40}}?\b(?:at|near)\s*:?\s+", re.I),
        Kind.STORE,
    ),
    _Lead(re.compile(r"\bpick\s?-?up\b[^.!?]{0,40}?\bfrom\s*:?\s+", re.I), Kind.STORE),
    _Lead(
        re.compile(
            r"\b(?:my|your|selected|preferred|current|chosen|nearest)\s+store\s*:?\s+", re.I
        ),
        Kind.STORE,
    ),
    _Lead(re.compile(r"(?:^|\s)store\s*:\s*", re.I), Kind.STORE),
    _Lead(re.compile(r"\b(?:check\s+)?(?:nearby|other)\s+stores?\s*:?\s+", re.I), Kind.STORE),
    _Lead(
        re.compile(r"\b(?:deliver(?:ing)?|delivery|ship(?:ping)?)\s+to\s*:?\s+", re.I),
        Kind.PLACE,
    ),
    _Lead(re.compile(r"\bstores?\s+near\s*:?\s+", re.I), Kind.PLACE),
    # "Shipping, arrives tomorrow to Springfield, 00000": a promise that ends in the address.
    _Lead(
        re.compile(
            r"\b(?:arriv\w*|get\s+it|deliver\w*|ship\w*|estimated)\b[^.!?]{0,60}?\bto\s+", re.I
        ),
        Kind.PLACE,
        postal=True,
    ),
)
_CAP = re.compile(r"[A-Z\u00c0-\u00d6\u00d8-\u00de][\w'\u2019.&-]*")
_POSTAL = re.compile(r"\d{5}(?:-\d{4})?")
_NUMBER = re.compile(r"\d{1,4}(?:st|nd|rd|th)?", re.I)
# Small words inside a place's name: "Mall of America".
_JOINS = frozenset(("of", "the", "de", "la", "del", "&"))
_ABBREVIATIONS = frozenset(("st", "mt", "ft", "ste"))
_EDGES = ",.;:\u2022\u00b7|()[]{}\u2013\u2014-"
_BREAKS = "([{\u2022\u00b7|\u2013\u2014"
_DASHES = frozenset(("-", "\u2013", "\u2014"))
_SEGMENTS = re.compile(r"[?!\u2022\u00b7|]|\.\s|\s[-\u2013\u2014]\s")
# Capitalised words that end a place: what follows it is the availability or a control.
# One string each: a word list reads best as words.
_STOP = frozenset(
    """ready today tomorrow tonight now open opens opening closed closes closing order orders
    free get arrives arriving pickup pick delivery deliver delivering shipping ship ships
    not see check change update edit select available unavailable in out only sold details
    more info hours directions as by for until from with and or add view map aisle est
    estimated mon tue tues wed thu thur thurs fri sat sun monday tuesday wednesday thursday
    friday saturday sunday jan feb mar apr jun jul aug sep sept oct nov dec january
    february march april june july august september october november december""".split()  # noqa: SIM905
)
# Words that never name a place alone: labels, the shops' own names, a country.
_LABELS = _STOP | frozenset(
    """store stores my your the a an location locations address zip code postal enter find
    nearby other near me home new search shop online buy best depot target walmart amazon
    costco newegg ebay etsy aliexpress sign account cart menu all departments services same
    day next standard express one two hour checkout curbside drive up items item country
    another united states usa us canada mexico international worldwide puerto rico alaska
    hawaii kingdom uk europe help gift registry lists list deals weekly ad circle plus
    prime membership member members rewards pharmacy optical photo auto center fulfillment
    fulfilled stock left""".split()  # noqa: SIM905
)
# A word right after a lead that makes it an option, not a place: "Ship to Home".
_OPTIONS = frozenset(("home", "store", "stores", "me", "you", "checkout", "online"))


@dataclass(frozen=True)
class _Run:
    start: int
    end: int
    words: tuple[str, ...]
    coded: bool


def _word(raw: str) -> str:
    return raw.strip(_EDGES)


def _kind(word: str) -> str:
    """How a word can take part in a place: postal, name, number, join, or not at all."""
    if _POSTAL.fullmatch(word):
        return "postal"
    if _CAP.fullmatch(word) and word.lower() not in _STOP:
        return "name"
    if _NUMBER.fullmatch(word):
        return "number"
    return "join" if word.lower() in _JOINS else ""


def _tokens(text: str, start: int) -> Iterator[tuple[int, str]]:
    for match in re.finditer(r"\S+", text[start:]):
        yield start + match.start(), match.group()


def _run(text: str, start: int) -> _Run | None:
    """The place that starts at `start`: names, postal codes, numbers and joins between."""
    kept: list[tuple[int, str, str]] = []
    for offset, raw in _tokens(text, start):
        word = _word(raw)
        # A dash joins two parts of one place: "Jordan - Springfield 00000".
        kind = "join" if raw in _DASHES else _kind(word) if word and raw[0] not in _BREAKS else ""
        if not kind:
            break
        kept.append((offset, raw, kind))
        if raw[-1] in ".;:\u00b7\u2022|" and word.lower() not in _ABBREVIATIONS:
            break
    while kept and kept[-1][2] in {"number", "join"}:
        kept.pop()
    if not kept:
        return None
    offset, raw, _ = kept[-1]
    end = offset + len(raw.rstrip(_EDGES))
    found = tuple(_word(r) for _, r, _ in kept)
    return _Run(kept[0][0], end, found, any(k == "postal" for _, _, k in kept))


def _named(run: _Run, *, postal: bool) -> bool:
    if len(run.words) > _MAX_WORDS or run.words[0].lower() in _OPTIONS:
        return False
    if any(re.search(r"\.[a-z]{2,}$", w) for w in run.words):
        return False  # "Walmart.com" is the seller, not a place
    if postal or run.coded:
        return run.coded
    return any(_CAP.fullmatch(w) and w.lower() not in _LABELS for w in run.words)


def statements(text: str) -> tuple[Span, ...]:
    """Each place a line states after a lead ("Pickup at", "Ship to"), in order."""
    if not text or len(text) > LINE_LIMIT:
        return ()
    found: list[Span] = []
    for lead in _LEADS:
        for match in lead.pattern.finditer(text):
            run = _run(text, match.end())
            if run and run.start == match.end() and _named(run, postal=lead.postal):
                found.append(Span(run.start, run.end, lead.kind))
    return _apart(found)


def _apart(spans: list[Span]) -> tuple[Span, ...]:
    kept: list[Span] = []
    for span in sorted(spans, key=lambda s: (s.start, -s.end)):
        if not kept or span.start >= kept[-1].end:
            kept.append(span)
    return tuple(kept)


def _segments(text: str) -> Iterator[tuple[int, int]]:
    start = 0
    for match in _SEGMENTS.finditer(text):
        yield start, match.start()
        start = match.end()
    yield start, len(text)


def widget_places(text: str) -> tuple[Span, ...]:
    """The places a store or location widget shows with no lead ("Springfield Mall").

    A place fills its piece of the text, up to a separator or a word that ends it ("Open
    until 10 pm", "Update location"): "How do you want your items?" is not one.
    """
    found: list[Span] = []
    for start, end in _segments(text):
        piece = text[start:end]
        skip = len(piece) - len(piece.lstrip())
        run = _run(text[:end], start + skip)
        if run is None or run.start != start + skip or not _named(run, postal=False):
            continue
        rest = text[run.end : end].strip(_EDGES + " ").split()
        if not rest or rest[0].strip(_EDGES).lower() in _STOP:
            found.append(Span(run.start, run.end, Kind.PLACE if run.coded else Kind.STORE))
    return _apart(found)


def place_runs(text: str) -> tuple[Span, ...]:
    """Every run of names and postal codes that names a place, wherever it stands."""
    found: list[Span] = []
    position = 0
    for offset, _ in _tokens(text, 0):
        if offset < position:
            continue
        run = _run(text, offset)
        if run and run.start == offset:
            position = run.end
            if _named(run, postal=False):
                found.append(Span(run.start, run.end, Kind.PLACE if run.coded else Kind.STORE))
    return tuple(found)


_PLACED = re.compile(r"\b(?:ship\w*|deliver\w*|zip|postal|location)\b.*\b\d{5}(?:-\d{4})?\b", re.I)
_SELECTED = re.compile(r"\bstore\b.*\bselected\b|\bselected\b.*\bstore\b", re.I)


def place_label(value: str) -> bool:
    """An aria-label, title or alt that names the reader's place: "Store: Springfield Mall"."""
    text = " ".join(value.split())
    return bool(
        _PLACED.search(text) or statements(text) or (_SELECTED.search(text) and place_runs(text))
    )


def has_marker(text: str) -> bool:
    return any(marker[1:-1] in text for marker in MARKERS)
