"""Join one call's listings into confirmed offers, variants, a summary and counts."""

import re
from collections import Counter
from collections.abc import Iterable
from decimal import ROUND_HALF_EVEN, Decimal
from statistics import median

from hearth.cars.contracts import Coverage
from hearth.products.contracts import (
    Listing,
    Offer,
    ProductReport,
    SourceLine,
    Summary,
    Variant,
    VariantLine,
)
from hearth.products.identity import classify, condition, missing_feature, variant
from hearth.products.query import ProductQuery
from hearth.products.text import words

# An offer under 60% of its variant's median is more often a part, a used unit or a wrong
# listing than a deal (the Restored XM6 at $266 against $348 new, 2026-11-26), so it is shown
# with a check and left out of the summary rather than trusted or dropped.
_FAR_BELOW = Decimal("0.6")
_FLAG = "check: far below the others"
_CENT = Decimal("0.01")
_LEFT_OUT = {
    "bundle": "bundles",
    "accessory": "accessories",
    "other": "other products",
    "unconfirmed": "unconfirmed",
}
_USED = frozenset(("refurbished", "open box", "used"))


def _verdicts(q: ProductQuery, rows: Iterable[Listing]) -> list[Offer]:
    offers = []
    for row in rows:
        verdict, reason = classify(q, row)
        offers.append(Offer(listing=row, verdict=verdict, reason=reason, variant=variant(q, row)))
    return offers


def _exclusion(q: ProductQuery, offer: Offer) -> str | None:
    row = offer.listing
    if offer.verdict != "match":
        return _LEFT_OUT[offer.verdict]
    # Stores label refurbished, open box and used offers; an unlabelled one is sold as new.
    used = condition(row) in _USED
    if used != (q.market == "used"):
        return "refurbished, open box or used" if used else "new"
    if feature := missing_feature(q, row, offer.variant):
        return f"without {feature!r}"
    low, high = q.min_price, q.max_price
    if (low is not None and row.price < low) or (high is not None and row.price > high):
        return "outside the price bounds"
    return None


def _pinned(q: ProductQuery) -> frozenset[str]:
    """Variant dimensions the asked features already fix, so they do not split groups."""
    asked = " ".join(words(" ".join(q.features)))
    dims = set()
    if re.search(r"\b\d+ ?(?:gb|tb)\b", asked):
        dims.add("storage")
    if re.search(r"\bwi ?fi\b|\bcellular\b", asked):
        dims.add("connectivity")
    if any(w in asked.split() for w in ("black", "white", "silver", "blue", "gray", "grey")):
        dims.add("colour")
    return frozenset(dims)


def _key(offer: Offer, pinned: frozenset[str]) -> Variant:
    return tuple((k, v) for k, v in offer.variant if k not in pinned)


def _name(key: Variant) -> str:
    return " · ".join(v for _, v in key) or "no other variant words"


def _join_aggregators(offers: list[Offer]) -> list[Offer]:
    """An aggregator row for a merchant's own row (same price, variant, condition) joins it."""
    own = {
        (o.listing.store, o.listing.price, o.variant, o.listing.condition): i
        for i, o in enumerate(offers)
        if o.listing.via is None
    }
    joined = list(offers)
    kept: list[int] = []
    for index, offer in enumerate(offers):
        row = offer.listing
        match = own.get((row.store, row.price, offer.variant, row.condition))
        if row.via is not None and match is not None:
            target = joined[match]
            joined[match] = target.model_copy(
                update={"also_via": tuple(dict.fromkeys((*target.also_via, row.via)))}
            )
        else:
            kept.append(index)
    return [joined[i] for i in kept]


def _flag(offers: list[Offer], pinned: frozenset[str]) -> list[Offer]:
    groups: dict[Variant, list[Decimal]] = {}
    for offer in offers:
        groups.setdefault(_key(offer, pinned), []).append(offer.listing.price)
    flagged = []
    for offer in offers:
        prices = groups[_key(offer, pinned)]
        far = len(prices) >= 3 and offer.listing.price < _FAR_BELOW * median(prices)
        flagged.append(offer.model_copy(update={"flags": (_FLAG,)}) if far else offer)
    return flagged


def _where(offer: Offer) -> str:
    row = offer.listing
    return f"{row.store} via {row.via}" if row.via else row.store


def _summary(offers: list[Offer], groups: int) -> Summary | None:
    trusted = [o for o in offers if not o.flags]
    if not trusted:
        return None
    best = min(trusted, key=lambda o: o.listing.price)
    middle = median(o.listing.price for o in trusted) if groups == 1 else None
    listed = next((o for o in trusted if o.listing.list_price), None)
    return Summary(
        stores=len({o.listing.store for o in trusted}),
        lowest=best.listing.price,
        lowest_store=_where(best),
        median=middle.quantize(_CENT, ROUND_HALF_EVEN) if middle is not None else None,
        list_price=listed.listing.list_price if listed else None,
        list_price_store=listed.listing.store if listed else None,
    )


def _variant_lines(offers: list[Offer], pinned: frozenset[str]) -> tuple[VariantLine, ...]:
    groups: dict[Variant, list[Offer]] = {}
    for offer in offers:
        if not offer.flags:
            groups.setdefault(_key(offer, pinned), []).append(offer)
    if len(groups) < 2:
        return ()
    lines = []
    for key, members in groups.items():
        best = min(members, key=lambda o: o.listing.price)
        lines.append(
            VariantLine(
                name=_name(key),
                offers=len(members),
                lowest=best.listing.price,
                store=_where(best),
            )
        )
    return tuple(sorted(lines, key=lambda line: line.lowest))


def _products(offers: list[Offer], pinned: frozenset[str]) -> int:
    """Distinct products, estimated: the asked one by variant, others by model number."""
    keys: set[tuple[str, str]] = set()
    for offer in offers:
        if offer.verdict == "match":
            keys.add(("asked", _name(_key(offer, pinned))))
            continue
        title = words(offer.listing.title)
        number = next((w for w in title if re.search(r"\d", w) and re.search(r"[a-z]", w)), None)
        keys.add((offer.verdict, number or " ".join(title[:4])))
    return len(keys)


def assemble(
    q: ProductQuery,
    rows: tuple[Listing, ...],
    coverage: tuple[Coverage, ...],
    notes: tuple[str, ...],
) -> ProductReport:
    offers = _verdicts(q, rows)
    pinned = _pinned(q)
    left: Counter[str] = Counter()
    confirmed: list[Offer] = []
    for offer in offers:
        if reason := _exclusion(q, offer):
            left[reason] += 1
        else:
            confirmed.append(offer)
    confirmed = _flag(_join_aggregators(confirmed), pinned)
    confirmed.sort(key=lambda o: (o.listing.price, o.listing.store))
    variants = _variant_lines(confirmed, pinned)
    sources = Counter(r.source for r in rows)
    matched = Counter(o.listing.source for o in confirmed)
    return ProductReport(
        query=q,
        offers_read=len(rows),
        products=_products(offers, pinned),
        matched=len(confirmed),
        stores=len({o.listing.store for o in confirmed}),
        offers=tuple(confirmed),
        summary=_summary(confirmed, max(1, len(variants))),
        variants=variants,
        left_out=tuple(sorted(left.items(), key=lambda item: -item[1])),
        sources=tuple(SourceLine(source=s, read=n, matched=matched[s]) for s, n in sources.items()),
        coverage=coverage,
        notes=notes,
    )
