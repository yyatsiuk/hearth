"""Where a title names the asked model: at its head, or only as another product's label.

Read live on 2026-11-26 for "Nintendo Switch 2" at Target, Walmart, Best Buy, Newegg, B&H
and Bing Shopping: a game names itself first and carries the console as a trailing or
bracketed label ("Donkey Kong Bananza - Nintendo Switch 2", "Minecraft - Nintendo Switch 2",
"Nintendo Switch Sports Resort - Nintendo Switch 2 (Digital)"), while the console's own rows
name it at the head, after a condition or carrier word at most ("Nintendo Switch 2 Console",
"Restored Nintendo Switch 2 System", "Nintendo Switch 2 The Legend of Zelda 40th
Anniversary Edition", the edition console). Best Buy leaves the brand out ("Switch 2 System").
"""

import re

from hearth.offers.products.lexicon import CARRIER_WORDS
from hearth.offers.products.text import compact, word_span

Span = tuple[int, int]
LABEL = "another product, with the model only as its label"
# Words that may stand before the model in its own title: condition, sealing, a carrier.
_LEAD = (
    frozenset(
        "new newest latest brand sealed factory restored refurbished renewed certified "  # noqa: SIM905
        "premium open box pre owned used unlocked inch".split()
    )
    | CARRIER_WORDS
)
# Words a label may carry after the model: "- Nintendo Switch 2 Edition", "(Digital)".
_LABEL_WORDS = frozenset(
    "edition digital physical download code version exclusive target sponsored standard "  # noqa: SIM905
    "game games video".split()
)
# A title separates a label from the product it belongs to with " - ", ":", "|" or "(".
_SEPARATOR = re.compile(r"\s-|-\s|[:|(\[,]")
_YEAR = re.compile(r"^20[12]\d$")


def _occurrences(title: tuple[str, ...], word: str) -> list[Span]:
    found: list[Span] = []
    offset = 0
    while offset < len(title) and (span := word_span(title[offset:], word)) is not None:
        found.append((span[0] + offset, span[1] + offset))
        offset += span[0] + 1
    return found


def window(core: tuple[str, ...], title: tuple[str, ...]) -> Span | None:
    """The tightest run of the title that holds every core word, earliest on a tie."""
    places = [_occurrences(title, word) for word in core]
    if not core or not all(places):
        return None
    best: Span | None = None
    for start in sorted({s for spans in places for s, _ in spans}):
        picked = [next((sp for sp in spans if sp[0] >= start), None) for spans in places]
        if any(p is None for p in picked):
            continue
        spans = [p for p in picked if p is not None]
        found = (min(s for s, _ in spans), max(e for _, e in spans))
        if best is None or found[1] - found[0] < best[1] - best[0]:
            best = found
    return best


def _unknown(lead: tuple[str, ...], asked: frozenset[str]) -> int:
    """Words before the model that name something else: not asked, not a condition or year."""
    return sum(
        1
        for word in lead
        if word not in asked and word not in _LEAD and not word.isdigit() and not _YEAR.match(word)
    )


def core_words(required: tuple[str, ...], brand: str) -> tuple[str, ...]:
    """The model words without the brand, which a label carries as well as the product."""
    return tuple(w for w in required if compact(w) != compact(brand)) or required


def _lead(required: tuple[str, ...], brand: str, title: tuple[str, ...]) -> tuple[int, int, Span]:
    """Unknown lead words and where the model starts (with its brand), and the core run."""
    found = window(core_words(required, brand), title)
    if found is None:
        return 0, 0, (0, 0)
    asked = frozenset(compact(w) for w in (*required, brand))
    start = found[0]
    while start > 0 and title[start - 1] in asked:
        start -= 1
    return _unknown(title[:start], asked), start, found


def another_product(
    required: tuple[str, ...], brand: str, title: tuple[str, ...], gaps: tuple[str, ...]
) -> str | None:
    """A title that names another product first and the model only as its label."""
    unknown, start, (_, end) = _lead(required, brand, title)
    if unknown == 0:
        return None
    label = start < len(gaps) and bool(_SEPARATOR.search(gaps[start]))
    trailing = all(word in _LABEL_WORDS for word in title[end + 1 :])
    # One unknown word is the title's own brand ("Apple iPhone 17" for "iPhone 17") unless
    # a separator sets the model apart as the last thing in the title ("Minecraft - ...").
    if unknown >= 3 or (label and (unknown >= 2 or trailing)):
        return LABEL
    return None


def label_name(required: tuple[str, ...], brand: str, title: tuple[str, ...]) -> tuple[str, ...]:
    """The other product's own name in a label title ("mario kart world"), two words at least."""
    _, start, _ = _lead(required, brand, title)
    asked = {compact(w) for w in (*required, brand)}
    name = list(title[:start])
    while name and (name[0] in asked or name[0] in _LEAD):
        name.pop(0)
    return tuple(name) if len(name) >= 2 else ()


def holds_name(title: tuple[str, ...], names: frozenset[tuple[str, ...]]) -> str | None:
    """The first other product in the title, preferring its full name at the same position."""
    sizes = sorted({len(name) for name in names}, reverse=True)
    for i in range(1, len(title)):
        for size in sizes:
            if (name := title[i : i + size]) in names:
                return " ".join(name)
    return None


def brandless(required: tuple[str, ...], brand: str, title: tuple[str, ...]) -> bool:
    """A title that leaves out the brand and starts with the rest of the model ("Switch 2
    System" at Best Buy for "Nintendo Switch 2"); two words at least, so it is not a guess."""
    core = core_words(required, brand)
    if len(core) < 2 or len(core) == len(required):
        return False
    found = window(core, title)
    return found is not None and _unknown(title[: found[0]], frozenset()) == 0
