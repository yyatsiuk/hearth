"""The words a product call types into each store's search box.

The model alone left the asked tier out: on 2026-11-26 the stores' first page for "Apple
iPhone 17" held other tiers, carrier and restored phones, and no new unlocked 256GB phone. So
the first search carries the asked features that narrow it the way a person types them
(storage, size, colour, "unlocked", Wi-Fi or cellular); when no store page has the product,
a second search per store that read uses the other wording, features dropped if they were
sent and added if they were not.
"""

import re

from hearth.offers.products.query import ProductQuery
from hearth.offers.products.text import normalize, phrase_span, words
from hearth.offers.products.variants import feature_dimension

_SIZE = re.compile(r"\d+(?:\.\d+)? (?:inch|quart)")


def _held(q: ProductQuery, feature: str) -> bool:
    """A feature the model words already say ("65" in "Samsung S90F 65 inch OLED")."""
    return phrase_span(words(q.search_text), feature) is not None


def narrowing(q: ProductQuery) -> tuple[str, ...]:
    """Asked features a person types into a store's search, in the caller's spelling."""
    found = (
        feature
        for feature in q.features
        if not _held(q, feature)
        and (
            feature_dimension(feature) is not None
            or _SIZE.fullmatch(normalize(feature))
            or normalize(feature) == "unlocked"
        )
    )
    return tuple(dict.fromkeys(found))


def wordings(q: ProductQuery) -> tuple[str, str | None]:
    """The first search's words and the other wording, if there is one."""
    base = q.search_text
    if narrowed := narrowing(q):
        return f"{base} {' '.join(narrowed)}", base
    others = tuple(dict.fromkeys(f for f in q.features if not _held(q, f)))
    return base, (f"{base} {' '.join(others)}" if others else None)
