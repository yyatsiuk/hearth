"""An address stays with the business name a reply selected next to it.

Ranking kept a store's or clinic's name (it holds the question's words) and skipped the
street and city lines under it, which hold none: "Walgreens Pharmacy at 801 16th St"
came back without "801 16TH ST / Denver, CO 80202" (2026-11-26).
"""

import re
from collections.abc import Iterator, Sequence

from hearth.answers.passages.blocks import Block

_STREET = re.compile(
    r"^\d{1,6}[A-Za-z]?\s+(?:[NSEW]\.?\s+)?[\w.' -]{1,40}?\b(?:st|street|ave|avenue|blvd|"
    r"boulevard|rd|road|dr|drive|way|ln|lane|pkwy|parkway|hwy|highway|ct|court|pl|place|"
    r"sq|square|ter|terrace|cir|circle|pike|plaza|trail|loop)\b\.?",
    re.I,
)
# "Denver, CO 80202", "San Jose, California 95112", "WA. 98122".
_CITY = re.compile(
    r"^(?:[A-Za-z .'-]+,\s*)?(?:[A-Z]{2}|[A-Z][a-z]+(?: [A-Z][a-z]+)?)\.?,?\s+\d{5}(?:-\d{4})?\b"
)
_PHONE = re.compile(
    r"^(?:(?:phone|tel|call)\b:?\s*)?\+?1?[\s.-]?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}$", re.I
)
_LABEL = re.compile(r"^(?:address|location|phone|telephone|call us):?$", re.I)
_NEAR = 6
_LINE_CHARS = 160


def _part(block: Block) -> str:
    """ "address", "phone" or "label" for a short line of a business's contact block."""
    text = block.text.strip()
    # A heading with nothing under it is a block without text.
    if not text or block.kind != "prose" or len(text) > _LINE_CHARS or text.count("\n") > 3:
        return ""
    first = text.splitlines()[0].strip()
    if _STREET.match(first) or any(_CITY.match(line.strip()) for line in text.splitlines()):
        return "address"
    if _PHONE.match(text):
        return "phone"
    return "label" if _LABEL.match(text) else ""


def _groups(page: Sequence[Block], lo: int, hi: int) -> Iterator[tuple[int, ...]]:
    """Runs of contact lines that hold an address, between two positions of one section."""
    run: list[int] = []
    for i in range(lo, hi):
        if _part(page[i]):
            run.append(i)
            continue
        if any(_part(page[k]) == "address" for k in run):
            yield tuple(run)
        run = []
    if any(_part(page[k]) == "address" for k in run):
        yield tuple(run)


def nearby_addresses(page: Sequence[Block], chosen: Sequence[int]) -> list[tuple[int, ...]]:
    """Address runs within a few blocks of a chosen block in the same section."""
    found: dict[tuple[int, ...], None] = {}
    taken = set(chosen)
    for i in chosen:
        lo, hi = max(0, i - _NEAR), min(len(page), i + _NEAR + 1)
        lo = next(k for k in range(lo, i + 1) if page[k].path == page[i].path)
        hi = next((k for k in range(i + 1, hi) if page[k].path != page[i].path), hi)
        for group in _groups(page, lo, hi):
            if fresh := tuple(k for k in group if k not in taken):
                found[fresh] = None
    return list(found)
