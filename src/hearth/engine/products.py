"""The product page's declared facts, followed by its ordinary reading."""

import html
import re
from collections.abc import Iterator
from dataclasses import dataclass

from hearth.connected_browser.catalog import public_product, public_shop
from hearth.engine.content import plain
from hearth.engine.product_data import Item, ProductData, elements, objects, product_data, scalar
from hearth.engine.product_price import different, money, visible_price
from hearth.engine.recovery import wayback
from hearth.engine.shop_fulfillment import fulfillment_fields
from hearth.engine.snapshot import PageSnapshot, text_content
from hearth.engine.structured_data import schema_types

_MAX_OFFERS = 5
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

    def fields(self) -> list[tuple[str, str]]:
        return [
            (k, v)
            for k, v in (
                ("Price", self.price),
                ("Availability", self.availability),
                ("Seller", self.seller),
                ("Variant", self.variant),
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


def _offers(item: Item, data: ProductData) -> tuple[Offer, ...]:
    result: dict[Offer, None] = {}
    for offer, variant_name in _offer_items(item, data):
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
        record = Offer(
            price,
            _name(offer.get("seller"), data),
            availability,
            variant_name or scalar(offer.get("sku")),
        )
        if record.fields():
            result[record] = None
    return tuple(result)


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
            (price, new.price),
            (old.availability, new.availability),
        )
        if all(not a or not b or a == b for a, b in pairs):
            return (
                Offer(
                    price,
                    old.seller or new.seller,
                    old.availability or new.availability,
                    old.variant or new.variant,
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


def product_reading(snapshot: PageSnapshot, *, known_product: bool = False) -> Reading | None:
    capture = wayback.snapshot_of(snapshot.final_url)
    url = capture.original if capture else snapshot.final_url
    layout = public_shop(url)
    catalog_product = layout is not None and public_product(url, layout)
    data = product_data(snapshot)
    if data is None:
        if not (known_product or catalog_product):
            return None
        heading = next((n for n in elements(snapshot.root) if n.tag == "h1" and n.rect), None)
        name = text_content(heading) if heading else snapshot.title
        data = ProductData(
            (("page heading" if heading else "page title", {"name": name}),),
            {},
            (heading,) if heading else (),
        )
    as_of = f" (as of {capture.captured.date().isoformat()})" if capture else ""
    fields, offers, sources = _facts(data)
    if catalog_product and layout and (shown := fulfillment_fields(snapshot.root, layout)):
        fields.update({key: value for key, value in shown.items() if key not in fields})
        if description := fields.pop("Description", ""):
            fields["Description"] = description
        sources.append("visible shop details")
    lines = [f"**Product** {literal(fields.pop('Product', ''))}".rstrip()]
    visible = next(
        (p for _, item in data.sources if (p := money(scalar(item.get("displayedPrice"))))), None
    )
    visible = visible or visible_price(snapshot.root, data.headings)
    prices = tuple(o.price for o in offers if o.price)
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
        warnings = ("product_price_missing",)
        if known_product:
            lines.append("- **Price** No identifiable price on this page.")
    for offer in offers[:_MAX_OFFERS]:
        parts = []
        for key, value in offer.fields():
            label = (
                "Declared price" if key == "Price" and "product_price_mismatch" in warnings else key
            )
            date = as_of if key in {"Price", "Availability"} else ""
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
