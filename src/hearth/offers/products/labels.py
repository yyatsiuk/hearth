"""The short name of a kind-of-product row: the brand and the product's own series or model.

A measure is never the series: on 2026-11-26 "8000PA $119.99 at Walmart" named a Roborock Q7
by its suction, and "Roborock Q10 6.5-inch" carried a cleaning path's width as its size.
"""

import re

from hearth.offers.products.lexicon import MEASURE
from hearth.offers.products.text import compact

# Words that end a product's own name in its title ("Qrevo Series 2 ProSE Robot Vacuum").
_STOP = frozenset(
    "robot robotic vacuum vacuums mop mops cleaner cleaners and with for combo in tv "  # noqa: SIM905
    "smart monitor".split()
)
_TRIM = ",;:()[]+|*"
_NAME_WORDS = 5


def _brand(brand: str) -> str:
    return brand.upper() if len(brand) <= 3 else brand.title()


def _model(raw: list[str], series: str, brand: str) -> str:
    """The series as the title writes it, with a short prefix ("QV 35S") and a numbered
    variant after it ("Q7 L5") when the title gives them."""
    clean = [word.strip(_TRIM) for word in raw]
    index = next((i for i, word in enumerate(clean) if compact(word) == compact(series)), None)
    if index is None:
        return series.upper()
    parts = [clean[index].upper()]
    before = clean[index - 1] if index else ""
    # A series that starts with its number keeps its letters ("QV 35S"); "AI B6" does not.
    if series[0].isdigit() and re.fullmatch(r"[A-Z]{1,3}", before) and before.casefold() != brand:
        parts.insert(0, before)
    after = compact(clean[index + 1]) if index + 1 < len(clean) else ""
    if re.search(r"[a-z]", after) and re.search(r"\d", after) and not MEASURE.match(after):
        parts.append(clean[index + 1].upper())
    return " ".join(parts)


def _first_words(raw: list[str], brand: str) -> str:
    """The brand and the first words of the title after it, cut at a comma or a product word."""
    start = next((i + 1 for i, word in enumerate(raw) if compact(word) == brand), 0)
    picked: list[str] = []
    for word in raw[start:]:
        clean = word.strip(_TRIM)
        if not clean or clean in {"-", "\u2013"} or clean.casefold() in _STOP:
            break
        picked.append(clean)
        if len(picked) == _NAME_WORDS or word.endswith((",", ";", ":")):
            break
    return " ".join(([_brand(brand)] if start and brand else []) + picked)


def label(
    title: str,
    brand: str,
    series: str | None,
    size: str | None,
    number: str | None,
    sized: bool,
) -> str:
    """Brand and series (and the size when the question names one), or brand and model
    number, or the brand and the first words of the title."""
    raw = title.split()
    head = f"{_brand(brand)} " if brand else ""
    if series:
        inches = f" {size}-inch" if size and sized else ""
        return f"{head}{_model(raw, series, brand)}{inches}"
    if number:
        return f"{head}{number}"
    return _first_words(raw, brand) or " ".join(raw[:_NAME_WORDS])
