"""Join one call's listings into confirmed offers, variants, a summary and counts."""

import re
from collections import Counter
from collections.abc import Iterable
from decimal import ROUND_HALF_EVEN, Decimal
from statistics import median

from hearth.offers.cars.contracts import Coverage
from hearth.offers.products.contracts import (
    Listing,
    Offer,
    ProductReport,
    SourceLine,
    Summary,
    Variant,
    VariantLine,
)
from hearth.offers.products.head import LABEL, holds_name, label_name
from hearth.offers.products.identity import classify, model_words
from hearth.offers.products.owner import FAILED
from hearth.offers.products.query import ProductQuery
from hearth.offers.products.stock import unpriced_reason
from hearth.offers.products.text import normalize, words
from hearth.offers.products.variants import condition, condition_exclusion, missing_feature, variant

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
_UNSTATED = {"region": "not marked international"}


def _verdicts(q: ProductQuery, rows: Iterable[Listing]) -> list[Offer]:
    offers = []
    for raw in rows:
        stated = condition(raw)
        row = raw.model_copy(update={"condition": stated}) if raw.condition != stated else raw
        verdict, reason = classify(q, row)
        offers.append(Offer(listing=row, verdict=verdict, reason=reason, variant=variant(q, row)))
    return _with_named(q, offers)


def _with_named(q: ProductQuery, offers: list[Offer]) -> list[Offer]:
    """A match that names one of the call's label products ("Nintendo Switch 2 Gaming Console
    with Mario Kart World", beside Target's "Mario Kart World - Nintendo Switch 2") is the
    product with a game: a bundle."""
    asked = model_words(q)
    names = frozenset(
        name
        for o in offers
        if o.reason == LABEL and (name := label_name(asked, asked[0], words(o.listing.title)))
    )
    if not names:
        return offers
    marked = []
    for offer in offers:
        found = holds_name(words(offer.listing.title), names) if offer.verdict == "match" else None
        update = {"verdict": "bundle", "reason": f"a bundle (with {found})"}
        marked.append(offer.model_copy(update=update) if found else offer)
    return marked


def _exclusion(q: ProductQuery, offer: Offer) -> str | None:
    row = offer.listing
    if offer.verdict != "match":
        return _LEFT_OUT[offer.verdict]
    if feature := missing_feature(q, row, offer.variant):
        return f"without {feature!r}"
    carrier = dict(offer.variant).get("carrier")
    if carrier and carrier not in normalize(" ".join((q.model, *q.features))):
        # A carrier's phone is locked to it and Bing shows its monthly price ($25.81).
        return "locked to a carrier"
    low, high = q.min_price, q.max_price
    if (low is not None and row.price < low) or (high is not None and row.price > high):
        return "outside the price bounds"
    return unpriced_reason(row) or condition_exclusion(q.market, row, allow_unstated=True)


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


def _single_valued(offers: list[Offer], pinned: frozenset[str]) -> frozenset[str]:
    """A colour or storage size only some titles state ("White", "256GB" for a Switch 2) is
    the same item; a dimension splits variants once titles state two values. A version's
    colourway follows the version."""
    found = set(pinned)
    for dim in ("colour", "storage"):
        values = {dict(o.variant).get(dim) for o in offers} - {None}
        versioned = dim == "colour" and any("version" in dict(o.variant) for o in offers)
        if len(values) < 2 or versioned:
            found.add(dim)
    return frozenset(found)


def _name(key: Variant) -> str:
    return " · ".join(v for _, v in key) or "no other variant words"


def _compatible(a: Offer, b: Offer) -> bool:
    """No variant dimension both rows state with different values."""
    left, right = dict(a.variant), dict(b.variant)
    return all(right[k] == v for k, v in left.items() if k in right)


def _join_aggregators(q: ProductQuery, offers: list[Offer]) -> list[Offer]:
    """An aggregator row joins the merchant's own row at the same price and a compatible
    variant; the store's own row, with its condition and seller, is the one kept."""
    joined = list(offers)
    dropped: set[int] = set()
    for index, offer in enumerate(offers):
        row = offer.listing
        if (
            row.via is None
            or offer.verdict != "match"
            or condition_exclusion(q.market, row, allow_unstated=True)
            or unpriced_reason(row)
        ):
            continue
        match = next(
            (
                i
                for i, own in enumerate(offers)
                if own.listing.via is None
                and own.verdict == "match"
                and (condition(own.listing) is not None or condition(row) is None)
                and (
                    own.listing.sold_by is not None
                    or row.sold_by is None
                    or condition_exclusion(q.market, own.listing, allow_unstated=True)
                    or unpriced_reason(own.listing)
                )
                and (own.listing.store, own.listing.price) == (row.store, row.price)
                and _compatible(own, offer)
            ),
            None,
        )
        if match is not None:
            target = joined[match]
            also = tuple(dict.fromkeys((*target.also_via, row.via)))
            joined[match] = target.model_copy(update={"also_via": also})
            dropped.add(index)
    return [o for i, o in enumerate(joined) if i not in dropped]


def _flag(offers: list[Offer], pinned: frozenset[str]) -> list[Offer]:
    """Each offer against its variant's median, or the product's when the variant is thin."""
    groups: dict[Variant, list[Decimal]] = {}
    sample = [o for o in offers if o.unconfirmed_reason is None]
    for offer in sample:
        groups.setdefault(_key(offer, pinned), []).append(offer.listing.price)
    every = [o.listing.price for o in sample]
    flagged = []
    for offer in offers:
        prices = groups.get(_key(offer, pinned), [])
        prices = prices if len(prices) >= 3 else every
        far = len(prices) >= 3 and offer.listing.price < _FAR_BELOW * median(prices)
        regular = offer.listing.regular
        # A "sale" to under a quarter of the page's own regular price is a monthly or
        # partial price (Bing: $25.81 against $879.00 for a carrier's iPhone 17).
        partial = regular is not None and offer.listing.price * 4 < regular
        flags = ((_FLAG,) if far else ()) + (
            ("check: price may be monthly or partial",) if partial else ()
        )
        flagged.append(offer.model_copy(update={"flags": flags}) if flags else offer)
    return flagged


def _where(offer: Offer) -> str:
    row = offer.listing
    return f"{row.store} via {row.via}" if row.via else row.store


def _usd(amount: Decimal) -> str:
    return f"${amount:,.2f}"


def _differs(offers: list[Offer]) -> list[Offer]:
    """An aggregator price for a store whose own page, read in this call, shows the same
    product and variant at another price gives way: the store row keeps a short note."""
    kept = list(offers)
    dropped: set[int] = set()
    for index, offer in enumerate(offers):
        row = offer.listing
        if row.via is None:
            continue
        own = [
            i
            for i, o in enumerate(kept)
            if o.confirmed_on_store_page and o.listing.store == row.store and _compatible(o, offer)
        ]
        if not own:
            continue
        target = min(own, key=lambda i: kept[i].listing.price)
        page = kept[target].listing.price
        note = f"{row.via} lists {_usd(row.price)}; {row.store}'s page says {_usd(page)}"
        if kept[target].note is None:
            kept[target] = kept[target].model_copy(update={"note": note})
        dropped.add(index)
    return [o for i, o in enumerate(kept) if i not in dropped]


def _not_stated(offer: Offer) -> Offer:
    row = offer.listing
    fields = {
        "condition": row.condition,
        "stock": row.stock,
        "shipping": row.shipping,
        "sold_by": row.sold_by,
    }
    missing = tuple(k for k, v in fields.items() if v is None)
    # The store's own stock defaults to new. Every other missing sale term needs verification.
    terms = []
    if row.condition is None and not (row.sold_by == "store" and row.via is None):
        terms.append("condition")
    if row.sold_by is None:
        terms.append("seller")
    return offer.model_copy(
        update={
            "not_stated": missing,
            "unconfirmed_reason": f"{' and '.join(terms)} not stated" if terms else None,
        }
    )


def _already_verified(lead: Offer, verified: list[Offer]) -> bool:
    """Target can repeat a selected item's card with only the same-tab navigation fragment."""
    row = lead.listing
    if row.source != "target" or row.via:
        return False
    url = row.url.removesuffix("#lnk=sametab")
    for offer in verified:
        own = offer.listing
        if (
            own.source == row.source
            and own.via is None
            and own.sold_by == "store"  # Marketplace labels can refer to different merchants.
            and own.url != row.url
            and own.url.removesuffix("#lnk=sametab") == url
            and own.price == row.price
            and _compatible(offer, lead)
            and row.sold_by in {None, own.sold_by}
            and row.condition in {None, own.condition or "new"}
            and row.membership == own.membership
            and all(
                given is None or given == covered
                for given, covered in (
                    (row.stock, own.stock),
                    (row.stock_where, own.stock_where),
                    (row.shipping, own.shipping),
                    (row.regular, own.regular),
                    (row.sale_end, own.sale_end),
                    (row.list_price, own.list_price),
                )
            )
            and (not row.sale or own.sale)
        ):
            return True
    return False


def _summary(offers: list[Offer], groups: int, by_version: bool = False) -> Summary | None:
    trusted = [o for o in offers if not o.flags]
    if not trusted:
        return None
    if by_version:
        # Versions differ in price by design; one lowest across them would mislead.
        return Summary(
            stores=len({o.listing.store for o in trusted}),
            store_pages=len({o.listing.store for o in trusted if o.listing.via is None}),
            lowest=None,
            lowest_store=None,
            median=None,
            median_of=0,
            by_version=True,
        )
    pages = [o for o in trusted if o.listing.via is None]
    others = [o for o in trusted if o.listing.via is not None]
    best = min(pages, key=lambda o: o.listing.price) if pages else None
    cheaper = min(others, key=lambda o: o.listing.price) if others else None
    if cheaper and best and cheaper.listing.price >= best.listing.price:
        cheaper = None
    middle = median(o.listing.price for o in pages) if pages and groups == 1 else None
    listed = next((o for o in pages if o.listing.list_price), None)
    return Summary(
        stores=len({o.listing.store for o in trusted}),
        store_pages=len({o.listing.store for o in pages}),
        lowest=best.listing.price if best else None,
        lowest_store=best.listing.store if best else None,
        median=middle.quantize(_CENT, ROUND_HALF_EVEN) if middle is not None else None,
        median_of=len(pages) if middle is not None else 0,
        unconfirmed=cheaper.listing.price if cheaper else None,
        unconfirmed_store=cheaper.listing.store if cheaper else None,
        unconfirmed_via=cheaper.listing.via if cheaper else None,
        list_price=listed.listing.list_price if listed else None,
        list_price_store=listed.listing.store if listed else None,
    )


def _variant_line(name: str, members: list[Offer]) -> VariantLine:
    pages = [o for o in members if o.listing.via is None]
    best = min(pages or members, key=lambda o: o.listing.price)
    return VariantLine(
        name=name,
        offers=len(members),
        lowest=best.listing.price,
        store=_where(best),
        confirmed=bool(pages),
    )


def _variant_lines(offers: list[Offer], pinned: frozenset[str]) -> tuple[VariantLine, ...]:
    groups: dict[Variant, list[Offer]] = {}
    for offer in offers:
        if not offer.flags:
            groups.setdefault(_key(offer, pinned), []).append(offer)
    if len(groups) < 2:
        return ()
    dims = dict.fromkeys(k for key in groups for k, _ in key)
    unstated = " · ".join(_UNSTATED.get(d, f"{d} not stated") for d in dims)
    lines = [_variant_line(_name(key) if key else unstated, m) for key, m in groups.items()]
    return tuple(sorted(lines, key=lambda line: (not line.confirmed, line.lowest)))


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


def _why(c: Coverage) -> str:
    """Why a store's search page gave nothing, in a few words, and why the user's browser
    did not read it instead when it was asked."""
    public, _, owner = c.reason.partition(FAILED)
    why = _public_why(c.model_copy(update={"reason": public}))
    return f"{why}, and {owner.rstrip('.')}" if owner else why


def _public_why(c: Coverage) -> str:
    reason = c.reason.rstrip(".")
    if reason.startswith("Refused ") and reason.endswith("not asked again"):
        return "not asked: refused " + reason.removeprefix("Refused ").split(",")[0]
    if reason == "Publisher already refused a read":
        return "not asked: refused earlier in this call"
    if c.status in {"refused", "paywall"}:
        detail = reason.removeprefix("Public source refused this read").strip(" ()")
        return f"refused ({detail.removeprefix('with a ')})" if detail else "refused"
    if c.status == "skipped":
        return "not asked: read budget reached"
    return reason.removeprefix("Public read failed: ").casefold() or "read failed"


def _not_read(coverage: tuple[Coverage, ...]) -> tuple[int, tuple[tuple[str, str], ...]]:
    searches = [c for c in coverage if not c.reason.startswith(("Product page", "Second wording"))]
    missing = tuple((c.source, _why(c)) for c in searches if c.status not in {"ok", "empty"})
    return len(searches), missing


def assemble(
    q: ProductQuery,
    rows: tuple[Listing, ...],
    coverage: tuple[Coverage, ...],
    notes: tuple[str, ...],
) -> ProductReport:
    # Joined before the filters, so an aggregator row takes the store row's condition.
    offers = _join_aggregators(q, _verdicts(q, rows))
    pinned = _pinned(q)
    left: Counter[str] = Counter()
    eligible: list[Offer] = []
    for offer in offers:
        if reason := _exclusion(q, offer):
            left[reason] += 1
        else:
            eligible.append(_not_stated(offer))
    confirmed = _differs([o for o in eligible if o.unconfirmed_reason is None])
    pinned = _single_valued(confirmed, pinned)
    leads = [
        o
        for o in eligible
        if o.unconfirmed_reason is not None and not _already_verified(o, confirmed)
    ]
    ranked = sorted(
        _flag([*confirmed, *leads], pinned),
        key=lambda o: (
            not o.confirmed_on_store_page,
            o.listing.via is not None,
            bool(o.flags),
            o.listing.price,
            o.listing.store,
        ),
    )
    confirmed = [o for o in ranked if o.unconfirmed_reason is None]
    variants = _variant_lines(confirmed, pinned)
    sources = Counter(r.source for r in rows)
    through = {r.source for r in rows if r.owner}
    matched = Counter(o.listing.source for o in ranked)
    unresolved = Counter(o.listing.source for o in leads)
    unstated = Counter(o.listing.source for o in leads if o.listing.condition is None)
    ranged = Counter(
        o.listing.source for o in offers if o.verdict == "match" and o.listing.price_range
    )
    return ProductReport(
        query=q,
        offers_read=len(rows),
        products=_products(offers, pinned),
        matched=len(ranked),
        stores=len({o.listing.store for o in ranked}),
        offers=tuple(ranked),
        summary=_summary(
            confirmed,
            max(1, len(variants)),
            by_version=bool(variants) and any("version" in dict(o.variant) for o in confirmed),
        ),
        variants=variants,
        left_out=tuple(sorted(left.items(), key=lambda item: -item[1])),
        sources=tuple(
            SourceLine(
                source=s,
                read=n,
                matched=matched[s],
                owner=s in through,
                ranges=ranged[s],
                unstated_condition=unstated[s],
                unconfirmed_terms=unresolved[s],
            )
            for s, n in sources.items()
        ),
        coverage=coverage,
        notes=notes,
        stores_asked=_not_read(coverage)[0],
        not_read=_not_read(coverage)[1],
    )
