"""One listing as an attributed row: every field a claim with the page it came from."""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Literal

from hearth.offers.cars.contracts import Claim, Ref, Row
from hearth.offers.cars.privacy import has_contact
from hearth.offers.homes.normalize import split_unit

Basis = Literal["unit", "from"]
# Each kind's price field: a monthly rent, an asking price, a sold price.
PRICE_FIELDS = ("rent_usd", "ask_usd", "sold_usd")


@dataclass(frozen=True)
class Listing:
    """What one card or one structured record states; None where it states nothing."""

    source: str
    listing_id: str
    url: str
    street: str
    price_field: str
    price: Decimal | None
    basis: Basis
    unit: str | None = None
    city: str | None = None
    state: str | None = None
    zip: str | None = None
    building: str | None = None
    price_high: Decimal | None = None
    beds: tuple[int, int] | None = None
    baths: tuple[Decimal, Decimal] | None = None
    sqft: tuple[int, int] | None = None
    features: tuple[str, ...] = ()
    listed_on: date | None = None
    days_on_site: int | None = None
    sold_on: date | None = None
    home_type: str | None = None
    point: tuple[float, float] | None = None
    in_area: bool | None = None
    extra: tuple[tuple[str, str], ...] = field(default=())


def _text(value: str | None) -> str | None:
    if value is None:
        return None
    text = " ".join(value.split())
    # Names and phone numbers of agents and landlords never become claims.
    return text if text and len(text) <= 120 and not has_contact(text) else None


def _pair(
    name: str, value: tuple[int, int] | tuple[Decimal, Decimal] | None
) -> list[tuple[str, object]]:
    if value is None:
        return []
    low, high = value
    return [(name, low)] if low == high else [(name, low), (f"{name}_high", high)]


def listing_row(item: Listing, ref: Ref) -> Row | None:
    """The attributed row for one listing, or None when it lacks a street or a price."""
    # An empty unit marks a building: its street line may still carry one unit's number.
    street, unit = split_unit(item.street)
    unit = unit if item.unit is None else (item.unit or None)
    street_text = _text(street)
    # A listing's own page can settle a feature without stating a price.
    if street_text is None or (item.price is not None and item.price <= 0):
        return None
    values: list[tuple[str, object]] = [
        ("listing_url", item.url),
        ("address", street_text),
        ("unit", _text(unit)),
        ("city", _text(item.city)),
        ("state", item.state),
        ("zip", item.zip),
        ("building", _text(item.building)),
        ("price_basis", item.basis),
        ("home_type", _text(item.home_type)),
        *_pair("beds", item.beds),
        *_pair("baths", item.baths),
        *_pair("sqft", item.sqft),
        ("listed_on", item.listed_on.isoformat() if item.listed_on else None),
        ("sold_on", item.sold_on.isoformat() if item.sold_on else None),
        ("in_area", item.in_area),
        *item.extra,
    ]
    claims = [
        Claim(field=name, value=value, unit=None, refs=(ref,))
        for name, value in values
        if value is not None and isinstance(value, (str, int, Decimal, bool))
    ]
    if item.price is not None:
        claims.append(Claim(field=item.price_field, value=item.price, unit="USD", refs=(ref,)))
    if item.price_high is not None and item.price is not None and item.price_high > item.price:
        claims.append(Claim(field="price_high_usd", value=item.price_high, unit="USD", refs=(ref,)))
    if item.days_on_site is not None and item.days_on_site >= 0:
        claims.append(
            Claim(field="days_on_site", value=item.days_on_site, unit="days", refs=(ref,))
        )
    if item.point is not None:
        claims.extend(
            Claim(field=name, value=Decimal(str(round(value, 6))), unit=None, refs=(ref,))
            for name, value in zip(("latitude", "longitude"), item.point, strict=True)
        )
    claims.extend(
        Claim(field="feature", value=label, unit=None, refs=(ref,))
        for label in dict.fromkeys(filter(None, map(_text, item.features)))
    )
    return Row(
        key=f"{item.source}/{item.listing_id}", kind="listing", refs=(ref,), claims=tuple(claims)
    )
