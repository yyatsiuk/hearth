"""The product reply: a header, a summary, compact offer rows and a source line; or JSON."""

from collections import Counter
from decimal import Decimal

from hearth.offers.products.contracts import Offer, ProductReport, Summary, VariantLine
from hearth.offers.products.owner import DOC, THROUGH
from hearth.offers.products.shops import SHOPS

_FAILED = {"refused": "Refused", "paywall": "Refused", "error": "Failed", "not_found": "Failed"}
_SECOND = "Second wording: "
_PAGE_THROUGH = "Product page read through the owner's browser."


def _usd(amount: Decimal) -> str:
    return f"${amount:,.2f}"


def _name(source: str) -> str:
    shop = SHOPS.get(source)
    return shop.name if shop else source


_SINGULAR = {
    "bundles": "bundle",
    "accessories": "accessory",
    "other products": "other product",
    "offers with no stated condition": "offer with no stated condition",
    "marketplace offers with no stated condition": "marketplace offer with no stated condition",
    "price ranges without a selected-item price": "price range without a selected-item price",
}


def _one(name: str, count: int) -> str:
    return _SINGULAR.get(name, name) if count == 1 else name


def _not_read(r: ProductReport) -> str:
    return stores_line(r.stores_asked, r.not_read)


def stores_line(asked: int, not_read: tuple[tuple[str, str], ...]) -> str:
    """ "4 of 6 stores read; Walmart and Target not asked: refused 6 minutes ago"."""
    groups: dict[str, list[str]] = {}
    for source, why in not_read:
        groups.setdefault(why, []).append(_name(source))
    clauses = (
        f"{' and '.join(names)} {why}"
        if why.startswith("not asked")
        else f"{', '.join(names)}: {why}"
        for why, names in groups.items()
    )
    return f"{asked - len(not_read)} of {asked} stores read; " + "; ".join(clauses)


def _searched(r: ProductReport) -> str:
    """The words typed into the stores' search, when they are not the model alone."""
    if len(r.searched) > 1:
        first, second = r.searched[0], r.searched[1]
        stores = f"{r.second_stores} store{'s' if r.second_stores != 1 else ''}"
        return f' · searched "{first}", then "{second}" at {stores}: no store confirmed the first'
    if r.searched and (r.searched[0] != r.query.search_text or r.second_skipped):
        why = f" ({r.second_skipped})" if r.second_skipped else ""
        return f' · searched "{r.searched[0]}"{why}'
    return ""


def owner_hint(stores: tuple[str, ...]) -> str:
    """Once in the first line: stores the user's browser could read once set up."""
    if not stores:
        return ""
    return (
        f"{' and '.join(stores)} can be read through the owner's browser once set up for"
        f" product-call searches ([connected_offers_search], {DOC})"
    )


def loud_line(stores: str, hint: str) -> str:
    """The first line's stores clause and the hint, each only when there is one."""
    return f"{'; '.join(part for part in (stores, hint) if part)}. " if stores or hint else ""


def _header(r: ProductReport) -> str:
    q = r.query
    asked = " · ".join((q.label, q.market))
    stores = f"{r.stores} store{'s' if r.stores != 1 else ''}"
    loud = loud_line(_not_read(r) if r.not_read else "", owner_hint(r.owner_hint))
    return (
        f"{asked}: {loud}{r.offers_read} offers read, {r.products} distinct products, "
        f"{r.matched} for this product at {stores}{_searched(r)}"
    )


def _unconfirmed(s: Summary) -> str:
    where = f"through {s.unconfirmed_via} only, not confirmed on a store page"
    price = f"{_usd(s.unconfirmed)} at {s.unconfirmed_store}" if s.unconfirmed else ""
    return f"lower {where}: {price}" if s.lowest is not None else f"{where}: lowest {price}"


def _summary(s: Summary, r: ProductReport) -> str:
    pages = f"{s.store_pages} with a store page" if s.store_pages else "none with a store page"
    parts = [f"{s.stores} stores, {pages}"]
    if s.by_version:
        parts.append("versions differ: lowest of each version below, no single lowest")
    if s.lowest is not None:
        partial = " of the stores read" if r.not_read else ""
        parts.append(f"lowest {_usd(s.lowest)} at {s.lowest_store}{partial}")
    if s.median is not None:
        parts.append(f"median {_usd(s.median)} of {s.median_of} store-page prices")
    elif r.variants and s.lowest is not None:
        parts.append("prices by variant below")
    if s.unconfirmed is not None:
        parts.append(_unconfirmed(s))
    if s.list_price is not None:
        parts.append(f"list price {_usd(s.list_price)} ({s.list_price_store})")
    flagged = sum(1 for o in r.offers if o.flags and o.unconfirmed_reason is None)
    if flagged:
        parts.append(f"{flagged} offer{'s' if flagged > 1 else ''} with a check not counted")
    return "Summary · " + " · ".join(parts)


def _sale(o: Offer) -> str | None:
    row = o.listing
    if not row.sale:
        return None
    text = f"sale, {row.regular_label} {_usd(row.regular)}" if row.regular else "sale"
    return f"{text}, ends {row.sale_end}" if row.sale_end else text


def _condition(o: Offer) -> str | None:
    row = o.listing
    if row.condition is None:
        return None
    text: str = row.condition
    if row.condition_text and row.condition_text.casefold() != text:
        text += f" ({row.condition_text})"
    return text


def _row(index: int, o: Offer, variants: bool, *, label_via: bool = False) -> str:
    """Only what the page states; the JSON names what it did not (`not_stated`)."""
    row = o.listing
    price = f"from {_usd(row.price)}" if row.price_range else _usd(row.price)
    store = row.store + (f", {THROUGH}" if row.owner else "")
    if label_via and row.via:
        store += f" via {row.via}"
    store += f" (also on {', '.join(o.also_via)})" if o.also_via else ""
    seller = {"store": "sold by the store", "marketplace seller": "marketplace seller"}
    seller_label = seller.get(row.sold_by or "")
    if row.condition is None and row.sold_by == "store" and row.via is None:
        seller_label = "condition not stated; sold by the store"
    fields = [
        f"{price} at {store}",
        _sale(o) or row.price_label,
        _condition(o),
        f"{row.stock} at {row.stock_where}" if row.stock and row.stock_where else row.stock,
        row.shipping,
        seller_label,
        row.membership,
        " · ".join(v for _, v in o.variant) if variants and o.variant else None,
        *o.flags,
        o.note,
        o.unconfirmed_reason,
    ]
    return f"{index}. " + " · ".join(f for f in fields if f) + f" · <{row.url}>"


_FIELDS = {"condition": "condition", "stock": "stock", "shipping": "shipping", "sold_by": "seller"}


def _legend(shown: tuple[Offer, ...]) -> str | None:
    counts = Counter(field for o in shown for field in o.not_stated)
    missing = [name for field, name in _FIELDS.items() if counts[field] * 2 > len(shown)]
    return f"Not stated on most rows: {', '.join(missing)}." if missing else None


def _rows(r: ProductReport) -> list[str]:
    shown = r.offers[: r.query.limit]
    variants = bool(r.variants)
    mixed = any(o.unconfirmed_reason and o.listing.via is None for o in shown)
    lines: list[str] = []
    for index, offer in enumerate(shown, 1):
        if not offer.confirmed_on_store_page and (
            index == 1 or shown[index - 2].confirmed_on_store_page
        ):
            if mixed:
                lines.append("Offers not confirmed on a store page:")
            else:
                vias = ", ".join(dict.fromkeys(o.listing.via for o in shown if o.listing.via))
                lines.append(f"Through {vias} only, not confirmed on a store page:")
        lines.append(_row(index, offer, variants, label_via=mixed))
    if len(r.offers) > len(shown):
        lines.append(f"{len(r.offers) - len(shown)} more offers in the JSON reply.")
    if legend := _legend(shown):
        lines.append(legend)
    return lines


def _variants(lines: tuple[VariantLine, ...]) -> str:
    items = (
        f"{v.name}: {_usd(v.lowest)} at {v.store}{'' if v.confirmed else ' only'} ({v.offers})"
        for v in lines
    )
    return "Variants · " + " · ".join(items)


def _sources(r: ProductReport) -> list[str]:
    read = [
        f"{_name(s.source)}{f', {THROUGH},' if s.owner else ''} {s.read} offers, "
        f"{s.matched} for this product"
        + (f" ({s.ranges} with only a range, no selected-item price)" if s.ranges else "")
        + (f" ({s.unconfirmed_terms} unconfirmed)" if s.unconfirmed_terms else "")
        for s in r.sources
    ]
    seen = {s.source for s in r.sources}
    empty: list[str] = []
    failed: dict[str, list[str]] = {}
    pages = Counter(c.source for c in r.coverage if c.reason == "Product page read.")
    pages_through = Counter(c.source for c in r.coverage if c.reason == _PAGE_THROUGH)
    for c in r.coverage:
        second = c.reason.startswith(_SECOND)
        if c.status in _FAILED and second:
            reason = c.reason.removeprefix(_SECOND)
            failed.setdefault("Second wording failed", []).append(f"{_name(c.source)} ({reason})")
        elif c.status in _FAILED and c.reason.startswith("Product page"):
            failed.setdefault("Product pages failed", []).append(f"{_name(c.source)} ({c.reason})")
        elif c.status in {"empty", "skipped"} and c.source not in seen and not second:
            empty.append(f"{_name(c.source)} ({c.reason.rstrip('.').casefold()})")
    lines = ["Sources · " + " · ".join(read)] if read else []
    if pages or pages_through:
        read_pages = [f"{_name(s)} {n}" for s, n in pages.items()]
        read_pages += [f"{_name(s)} {n} {THROUGH}" for s, n in pages_through.items()]
        lines.append("Product pages read · " + ", ".join(read_pages))
    if empty:
        lines.append("Nothing from · " + ", ".join(empty))
    lines.extend(f"{label} · {', '.join(items)}" for label, items in failed.items())
    return lines


def render(r: ProductReport) -> str:
    q = r.query
    lines = [_header(r)]
    if r.summary is None and not r.offers:
        lines.append(f"No offer for {q.search_text} at the stores read.")
    else:
        lines.append(_summary(r.summary, r) if r.summary else "No confirmed store price.")
        lines.extend(_rows(r))
        if r.variants:
            lines.append(_variants(r.variants))
    if r.left_out:
        lines.append("Left out · " + ", ".join(f"{n} {_one(name, n)}" for name, n in r.left_out))
    lines.extend(_sources(r))
    lines.extend(f"Note · {note}" for note in r.notes)
    return "\n".join(lines)
