"""The product page's declared facts, followed by its ordinary reading."""

import html
import re
from collections.abc import Iterator
from dataclasses import dataclass, replace

from hearth.connected_browser.catalog import public_product, public_shop
from hearth.engine.archive import wayback
from hearth.engine.content import plain
from hearth.engine.extract.product.data import Item, ProductData, objects, product_data, scalar
from hearth.engine.extract.product.fulfillment import fulfillment_fields
from hearth.engine.extract.product.price import (
    Price,
    buy_box_price,
    declared_money,
    different,
    money,
    visible_price,
)
from hearth.engine.extract.product.text_price import (
    declared_unit,
    item_price,
    main_heading,
    shows_price,
)
from hearth.engine.extract.structured_data import schema_types
from hearth.engine.snapshot.dom import text_content
from hearth.engine.snapshot.page import PageSnapshot

_MAX_OFFERS = 5
# The page's data has no price for the item, yet its text shows amounts: they may be the
# item's, another item's or a shipping cost (2026-11-30).
_UNVERIFIED = (
    "None in the page's product data; prices in the text below are not verified as this item's."
)
_AMOUNT = re.compile(r"[0-9]+(?:[.,][0-9]+)*")


def literal(value: str, limit: int = 400) -> str:
    value = " ".join(html.unescape(value).split())
    if len(value) > limit:
        value = value[:limit].rstrip() + "…"
    return re.sub(r"([\\`*~\[\]<>|]|(?<!\w)_|_(?!\w))", r"\\\1", value)


def _amount(value: object) -> str:
    text = scalar(value)
    return text if len(text) <= 40 and _AMOUNT.fullmatch(text) else ""


def _name(value: object, data: ProductData) -> str:
    return scalar(data.resolve(value).get("name")) or scalar(value)


@dataclass(frozen=True, slots=True)
class Offer:
    price: str
    seller: str
    availability: str
    variant: str
    condition: str = ""
    other_sellers: str = ""
    other_offers: str = ""
    sku: str = ""

    def fields(self) -> list[tuple[str, str]]:
        return [
            (k, v)
            for k, v in (
                ("Price", self.price),
                ("Availability", self.availability),
                ("Seller", self.seller),
                ("Variant", self.variant),
                ("SKU", self.sku),
                ("Condition", self.condition),
                ("Other sellers", self.other_sellers),
                ("Other offers", self.other_offers),
            )
            if v
        ]


def _price(offer: Item) -> str:
    currency = scalar(offer.get("priceCurrency"))
    low, high = (_amount(offer.get(k)) for k in ("lowPrice", "highPrice"))
    amount = _amount(offer.get("price"))
    if low and high:
        amount = low if low == high else f"{low}\u2013{high}"
    elif low or high:
        return ("From " if low else "Up to ") + " ".join(filter(None, (currency, low or high)))
    if not amount:
        return ""
    return " ".join(filter(None, (currency, amount)))


def _offer_items(item: Item, data: ProductData) -> Iterator[tuple[Item, str]]:
    entries = [(entry, "") for entry in objects(item.get("offers"))]
    if not entries:
        for linked in objects(item.get("hasVariant")):
            variant = data.resolve(linked)
            name = scalar(variant.get("name") or variant.get("sku"))
            entries.extend((offer, name) for offer in objects(variant.get("offers")))
    for entry, variant_name in entries:
        offer = data.resolve(entry)
        yield offer, variant_name
        if "AggregateOffer" in schema_types(offer.get("@type")):
            # The aggregate may name individual sellers without publishing its own bounds.
            for child in objects(offer.get("offers")):
                yield data.resolve(child), variant_name


def _same_item(offered: object, item: Item, data: ProductData) -> bool:
    if not offered:
        return True
    linked = data.resolve(offered)
    identity = ("@id", "sku", "url")
    compared = [
        (scalar(linked[k]), scalar(item[k])) for k in identity if linked.get(k) and item.get(k)
    ]
    return bool(compared) and all(a and a == b for a, b in compared)


def _offers(item: Item, data: ProductData) -> tuple[Offer, ...]:
    result: dict[Offer, None] = {}
    # Group only offers made directly on one Product; aggregates and variants carry
    # their own boundaries, even when their amounts happen to coincide.
    direct = "Product" in schema_types(item.get("@type")) and bool(item.get("offers"))
    for offer, variant in _offer_items(item, data):
        variant_name = variant
        if "AggregateOffer" in schema_types(offer.get("@type")):
            direct = False
        if not _same_item(offer.get("itemOffered"), item, data):
            direct = False
            subject = data.resolve(offer.get("itemOffered"))
            variant_name = variant_name or scalar(
                subject.get("name")
                or subject.get("sku")
                or subject.get("@id")
                or subject.get("url")
            )
        price = _price(offer)
        if not price:
            specs = [data.resolve(s) for s in objects(offer.get("priceSpecification"))]
            # A list or members-only price cannot stand in for the selling price.
            prices = {
                _price({"priceCurrency": offer.get("priceCurrency"), **s})
                for s in specs
                if not s.get("priceType") and not s.get("validForMemberTier")
            }
            price = prices.pop() if len(prices) == 1 else ""
        raw = scalar(offer.get("availability"))
        availability = raw.rsplit("/", 1)[-1] if "schema.org/" in raw else raw
        condition = scalar(offer.get("itemCondition")).rsplit("/", 1)[-1].removeprefix("schema:")
        record = Offer(
            price,
            _name(offer.get("seller"), data),
            _stock_label(availability),
            variant_name,
            condition,
            sku=scalar(offer.get("sku")),
        )
        if record.fields():
            result[record] = None
    records = tuple(result)
    return _seller_offers(records, scalar(item.get("sku")), data.site_names) if direct else records


def _stock_label(value: str) -> str:
    # Keep the source token alongside the readable status for exact evidence lookups.
    token = value.removeprefix("schema:")
    words = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", token).replace("_", " ")
    return f"{words.capitalize()} ({token})" if words != token else value


def _ranges(others: list[tuple[Offer, Price]], condition: str) -> str:
    groups: dict[tuple[str, str], list[Price]] = {}
    for offer, price in others:
        groups.setdefault((price.currency, offer.condition), []).append(price)
    bounds = []
    for (currency, kind), prices in groups.items():
        low = min(prices, key=lambda p: p.number).number
        high = max(prices, key=lambda p: p.number).number
        amount = str(low) if low == high else f"{low}\u2013{high}"
        text = " ".join(filter(None, (currency, amount)))
        bounds.append(
            f"{text} ({kind.removesuffix('Condition')})" if kind and kind != condition else text
        )
    return ", ".join(bounds)


def _seller_offers(
    records: tuple[Offer, ...], sku: str, site_names: frozenset[str]
) -> tuple[Offer, ...]:
    priced = [(offer, price) for offer in records if (price := declared_money(offer.price))]
    if len(records) < 2 or not priced:
        return records
    seller_skus: dict[str, set[str]] = {}
    for offer in records:
        if offer.sku and offer.seller:
            seller_skus.setdefault(offer.seller.casefold(), set()).add(offer.sku)
    # One merchant's different SKUs can be different sizes or models.
    if any(len(skus) > 1 for skus in seller_skus.values()):
        return records
    matches = [o for o in records if sku and o.sku == sku]
    if len(matches) != 1:
        matches = [o for o in (matches or records) if o.seller.casefold() in site_names]
    primary = matches[0] if len(matches) == 1 else None
    if len(priced) != len(records):
        # Keep partial declarations, with the attributable price ahead of the output cap.
        if primary and primary.price:
            records = (primary, *(o for o in records if o != primary))
        return records
    agreement = len({(p.currency, p.number, o.condition) for o, p in priced}) == 1
    if agreement:
        return (primary or _shared_offer(records),)
    if primary:
        sellers: list[tuple[Offer, Price]] = []
        other_offers: list[tuple[Offer, Price]] = []
        for offer, price in priced:
            if offer != primary:
                group = (
                    sellers
                    if offer.seller and offer.seller.casefold() != primary.seller.casefold()
                    else other_offers
                )
                group.append((offer, price))
        return (
            replace(
                primary,
                other_sellers=_ranges(sellers, primary.condition),
                other_offers=_ranges(other_offers, primary.condition),
            ),
        )
    return records


def _shared_offer(records: tuple[Offer, ...]) -> Offer:
    # No seller owns the shared price. Keep differing stock tied to the seller who stated it.
    stocks = {o.availability for o in records}
    names = ", ".join(dict.fromkeys(o.seller for o in records[:_MAX_OFFERS] if o.seller))
    stock = (
        records[0].availability
        if len(stocks) == 1
        else ", ".join(
            f"{o.seller}: {o.availability}" if o.seller else o.availability
            for o in records[:_MAX_OFFERS]
            if o.availability
        )
    )
    if len(records) > _MAX_OFFERS:
        names += f" ({len(records) - _MAX_OFFERS} additional offers omitted)"
    return replace(records[0], seller=names, availability=stock, sku="")


@dataclass(frozen=True, slots=True)
class Reading:
    prefix: str
    source: str
    warnings: tuple[str, ...]


def _description(value: object) -> str:
    text = scalar(value)
    if re.search(r"<(?:p|ul|div|span|br|li)\b", text, re.I):
        # The HTML fragment parser used by API readers drops active content.
        from hearth.engine.adapters.common import html_tree  # noqa: PLC0415 - imports documents

        try:
            text = plain(html_tree(text[:32000], "").root)
        except (ValueError, AssertionError):
            # A malformed declaration can upset HTMLParser. The escaped literal is still safe.
            return text
    return text


def _combine(first: tuple[Offer, ...], other: tuple[Offer, ...]) -> tuple[Offer, ...]:
    if not first or not other:
        return first or other
    if len(first) == len(other) == 1:
        old, new = first[0], other[0]
        price = old.price or new.price
        if (
            _amount(old.price)
            and (stated := money(new.price))
            and (qualified := money(f"{stated.currency} {old.price}"))
            and qualified.number == stated.number
        ):
            price = new.price
        # Two sellers, currencies or variants may legitimately disagree. Only fill holes
        # when all the stated offer fields are compatible.
        pairs = (
            (old.seller, new.seller),
            (old.variant, new.variant),
            (old.condition, new.condition),
            (old.sku, new.sku),
            (price, new.price),
            (old.availability, new.availability),
        )
        if all(not a or not b or a == b for a, b in pairs):
            return (
                replace(
                    old,
                    price=price,
                    seller=old.seller or new.seller,
                    availability=old.availability or new.availability,
                    variant=old.variant or new.variant,
                    condition=old.condition or new.condition,
                    sku=old.sku or new.sku,
                ),
            )
    return first if any(o.price for o in first) or not any(o.price for o in other) else other


def _facts(data: ProductData) -> tuple[dict[str, str], tuple[Offer, ...], list[str]]:
    fields: dict[str, str] = {}
    sources: list[str] = []
    offers: tuple[Offer, ...] = ()
    for source, item in data.sources:
        rating = data.resolve(item.get("aggregateRating"))
        rating_text = scalar(rating.get("ratingValue"))
        if rating_text and (scale := scalar(rating.get("bestRating"))):
            rating_text = f"{rating_text} out of {scale}"
        values = {
            "Product": scalar(item.get("name")),
            "Brand": _name(item.get("brand"), data),
            "Rating": rating_text,
            "Reviews": scalar(rating.get("reviewCount")),
            "Ratings": scalar(rating.get("ratingCount")),
            "Description": _description(item.get("description")),
        }
        additions = {k: v for k, v in values.items() if v and k not in fields}
        fields.update(additions)
        combined = _combine(offers, _offers(item, data))
        if additions or combined != offers:
            sources.append(source)
        offers = combined
    if not fields.get("Product") and data.headings:
        fields["Product"] = text_content(data.headings[0])
        sources.append("page heading")
    return fields, offers, sources


def _visible_price(snapshot: PageSnapshot, data: ProductData, *, missing: bool) -> Price | None:
    shown = next(
        (p for _, item in data.sources if (p := money(scalar(item.get("displayedPrice"))))), None
    )
    shown = shown or visible_price(snapshot.root, data.headings)
    # A buy box away from the heading only fills a price nothing else supplied.
    return shown or (buy_box_price(snapshot.root) if missing else None)


def _unpriced(
    snapshot: PageSnapshot, data: ProductData, text: str, as_of: str, *, denied: bool
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    """Price line, source and warnings for an item whose data and labels give no price.

    The one amount in the item's own block of text, marked as read from it. Otherwise the
    data's silence: a reply whose text shows amounts says they are unverified, never that
    the page has no price; one that shows none says so where the page is a product's.
    """
    if shown := item_price(snapshot.root, main_heading(snapshot.root, data.headings)):
        line = f"- **Price** {literal(shown)}{as_of} (read from the page text)"
        return (line,), ("page text",), ()
    if shows_price(text):
        return (f"- **Price** {_UNVERIFIED}",), (), ("product_price_missing",)
    denial = ("- **Price** No identifiable price on this page.",) if denied else ()
    return denial, (), ("product_price_missing",)


def _with_unit(
    snapshot: PageSnapshot, data: ProductData, offers: tuple[Offer, ...], warnings: tuple[str, ...]
) -> tuple[Offer, ...]:
    """A declared price keeps the unit or qualifier the item's block prints beside it.

    avtofilms.com.ua declares "3235.00" UAH and prints "3 235 ₴/пог.м", a price per running
    metre of a roll (2026-11-30). Only text beside the same amount counts (text_price.py).
    """
    if len(offers) != 1 or "product_price_mismatch" in warnings:
        return offers
    if not (stated := money(offers[0].price)):
        return offers
    heading = main_heading(snapshot.root, data.headings)
    if not (shown := declared_unit(snapshot.root, heading, stated.number)):
        return offers
    before, unit = shown
    price = offers[0].price + (unit if unit.startswith("/") or not unit else f" {unit}")
    return (replace(offers[0], price=f"{before} {price}" if before else price),)


def product_reading(
    snapshot: PageSnapshot, *, known_product: bool = False, text: str = ""
) -> Reading | None:
    """The product facts, or None for a page that is not one product's.

    `text` is the reading the facts go above: a price the facts lack must not be denied
    while it shows there (text_price.py).
    """
    capture = wayback.snapshot_of(snapshot.final_url)
    url = capture.original if capture else snapshot.final_url
    layout = public_shop(url)
    catalog_product = layout is not None and public_product(url, layout)
    data = product_data(snapshot, known_product=known_product or catalog_product)
    if data is None:
        return None
    as_of = f" (as of {capture.captured.date().isoformat()})" if capture else ""
    fields, offers, sources = _facts(data)
    if catalog_product and layout and (shown := fulfillment_fields(snapshot.root, layout)):
        fields.update({key: value for key, value in shown.items() if key not in fields})
        if description := fields.pop("Description", ""):
            fields["Description"] = description
        sources.append("visible shop details")
    lines = [f"**Product** {literal(fields.pop('Product', ''))}".rstrip()]
    prices = tuple(o.price for o in offers if o.price)
    visible = _visible_price(snapshot, data, missing=not prices)
    warnings: tuple[str, ...] = ()
    if visible and not prices:
        lines.append(f"- **Price** {literal(visible.text)}{as_of}")
        sources.append("visible price")
    elif (
        visible
        and len(offers) == 1
        and (stated := money(offers[0].price))
        and different(visible, stated)
    ):
        lines.append(f"- **Displayed price** {literal(visible.text)}{as_of}")
        sources.append("visible price")
        warnings = ("product_price_mismatch",)
    elif not prices:
        denied = known_product or catalog_product or bool(data.unused_reason)
        added, read_from, warnings = _unpriced(snapshot, data, text, as_of, denied=denied)
        lines.extend(added)
        sources.extend(read_from)
    if data.unused_reason:
        warnings += (f"product_data_unused:{data.unused_reason}",)
    if any(source == "JSON-LD" for source, _ in data.sources) and "JSON-LD" not in sources:
        warnings += ("product_data_unused:no_facts",)
    offers = _with_unit(snapshot, data, offers, warnings)
    for offer in offers[:_MAX_OFFERS]:
        parts = []
        for key, value in offer.fields():
            label = (
                "Declared price" if key == "Price" and "product_price_mismatch" in warnings else key
            )
            date = (
                as_of if key in {"Price", "Availability", "Other sellers", "Other offers"} else ""
            )
            parts.append(f"**{label}** {literal(value)}{date}")
        if len(offers) == 1:
            lines.extend(f"- {part}" for part in parts)
        else:
            lines.append("- " + " · ".join(parts))
    if len(offers) > _MAX_OFFERS:
        lines.append(f"- {len(offers) - _MAX_OFFERS} additional offers omitted.")
    lines.extend(f"- **{k}** {literal(v)}" for k, v in fields.items())
    source = ", ".join(dict.fromkeys(sources or [s for s, _ in data.sources]))
    return Reading("\n".join(lines) + f"\n\n*Product facts from {source}.*", source, warnings)
