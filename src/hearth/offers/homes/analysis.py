"""Join listings into homes, check each home against the asked bounds, and order them."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from hearth.offers.cars.contracts import Claim, Row
from hearth.offers.homes.buildings import merge_ranges
from hearth.offers.homes.contracts import Home, HomeQuery, Status
from hearth.offers.homes.normalize import feature_match, home_key
from hearth.offers.homes.places import dashed, in_place
from hearth.offers.homes.rows import PRICE_FIELDS


def _first(row: Row, field: str) -> Claim | None:
    return next((c for c in row.claims if c.field == field), None)


def value(row: Row, field: str) -> object:
    claim = _first(row, field)
    return None if claim is None else claim.value


def text(row: Row, field: str) -> str | None:
    found = value(row, field)
    return found if isinstance(found, str) else None


def number(row: Row, field: str) -> Decimal | None:
    found = value(row, field)
    if isinstance(found, bool) or not isinstance(found, (int, Decimal)):
        return None
    return Decimal(found)


def span(row: Row, field: str) -> tuple[Decimal, Decimal] | None:
    low = number(row, field)
    if low is None:
        return None
    high = number(row, f"{field}_high")
    return low, high if high is not None else low


def price(row: Row) -> Decimal | None:
    return next((p for field in PRICE_FIELDS if (p := number(row, field)) is not None), None)


def listing_key(row: Row) -> str:
    place = text(row, "zip") or dashed(text(row, "city") or "")
    return home_key(text(row, "address") or row.key, text(row, "unit"), place or None)


def join(rows: tuple[Row, ...]) -> tuple[tuple[Row, ...], ...]:
    """Listings of the same home: the same street, unit and ZIP; a building joins a building."""
    groups: dict[str, list[Row]] = defaultdict(list)
    for row in rows:
        groups[listing_key(row)].append(row)
    return tuple(tuple(group) for group in merge_ranges(list(groups.values())))


def offer(offers: tuple[Row, ...], beds: tuple[int | None, int | None] | None = None) -> Row:
    """The offer that prices the home.

    An offer for the asked bed count comes first, then a unit's own price before a
    building's starting price, then the lowest. A building price over every unit size
    (HotPads) never stands for one size when a site priced that size.
    """

    def rank(row: Row) -> tuple[int, int, int, Decimal]:
        fits = beds is not None and _within(span(row, "beds"), beds) is True
        return (
            0 if fits else 1,
            1 if text(row, "price_scope") else 0,
            0 if text(row, "price_basis") == "unit" else 1,
            price(row) or Decimal("Infinity"),
        )

    return min(offers, key=rank)


def _either(results: list[bool | None]) -> bool | None:
    if any(r is True for r in results):
        return True
    return None if any(r is None for r in results) else False


def _place(q: HomeQuery, row: Row) -> bool | None:
    lat, lon = number(row, "latitude"), number(row, "longitude")
    in_area = value(row, "in_area")
    return in_place(
        q.place,
        q.radius_mi,
        zip_code=text(row, "zip"),
        city=text(row, "city"),
        state=text(row, "state"),
        point=(float(lat), float(lon)) if lat is not None and lon is not None else None,
        in_area=in_area if isinstance(in_area, bool) else None,
    )


def _within(
    found: tuple[Decimal, Decimal] | None, bounds: tuple[int | None, int | None]
) -> bool | None:
    """True when every stated value fits, False when none can, None when some might."""
    if found is None:
        return None
    low, high = bounds
    lo, hi = found
    if (low is not None and hi < low) or (high is not None and lo > high):
        return False
    return ((low is None or lo >= low) and (high is None or hi <= high)) or None


def _price(q: HomeQuery, chosen: Row) -> bool | None:
    amount = price(chosen)
    if q.price is None or amount is None:
        return None if q.price is not None else True
    low, high = q.price
    if high is not None and amount > high:
        return False
    if text(chosen, "price_scope") == "all unit sizes" and q.beds is not None:
        return None  # the starting price may belong to a size that was not asked for
    if low is not None and amount < low:
        top = number(chosen, "price_high_usd")
        return None if top is not None and top >= low else False
    return True


def _baths(q: HomeQuery, chosen: Row) -> bool | None:
    found = span(chosen, "baths")
    if q.baths is None:
        return True
    if found is None:
        return None
    return True if found[0] >= q.baths else (False if found[1] < q.baths else None)


def features(offers: tuple[Row, ...]) -> tuple[str, ...]:
    return tuple(
        dict.fromkeys(str(c.value) for row in offers for c in row.claims if c.field == "feature")
    )


def _features(q: HomeQuery, offers: tuple[Row, ...], shown: tuple[str, ...]) -> bool | None:
    """Every asked feature shown: True; a listing page that names the kind but never this
    one: False; otherwise not stated (unknown is not a match)."""
    if all(feature_match(f, shown) for f in q.features):
        return True
    said = {str(c.value) for row in offers for c in row.claims if c.field == "page_says"}
    return False if any(f"{f}: does not" in said for f in q.features) else None


def check(q: HomeQuery, offers: tuple[Row, ...]) -> tuple[Status, tuple[str, ...], tuple[str, ...]]:
    chosen = offer(offers, q.beds)
    shown = features(offers)
    results: dict[str, bool | None] = {
        "place": _either([_place(q, row) for row in offers]),
        "price": _price(q, chosen),
        "beds": True if q.beds is None else _within(span(chosen, "beds"), q.beds),
        "baths": _baths(q, chosen),
        "features": _features(q, offers, shown),
    }
    misses = tuple(name for name, ok in results.items() if ok is False)
    unknown = tuple(name for name, ok in results.items() if ok is None)
    status: Status = "out" if misses else ("unchecked" if unknown else "in")
    return status, unknown, misses


def per_sqft(row: Row) -> Decimal | None:
    area, amount = span(row, "sqft"), price(row)
    if area is None or amount is None or area[0] != area[1] or area[0] <= 0:
        return None
    return (amount / area[0]).quantize(Decimal("0.01") if amount < 20_000 else Decimal(1))


def _day(row: Row, field: str) -> date | None:
    found = text(row, field)
    try:
        return date.fromisoformat(found) if found else None
    except ValueError:
        return None


@dataclass(frozen=True)
class _Order:
    q: HomeQuery

    def __call__(self, home: Home) -> tuple[object, ...]:
        chosen = offer(home.offers, self.q.beds)
        amount = price(chosen) or Decimal("Infinity")
        newest = self.q.sort == "newest" or (self.q.sort is None and self.q.sold)
        if newest:
            day = _day(chosen, "sold_on" if self.q.sold else "listed_on")
            age = number(chosen, "days_on_site")
            stamp = day.toordinal() if day else (-int(age) if age is not None else -(10**9))
            return (home.status != "in", -stamp, amount)
        if self.q.sort == "price_per_sqft":
            rate = per_sqft(chosen)
            return (home.status != "in", rate is None, rate or 0, amount)
        return (home.status != "in", amount)


def homes(q: HomeQuery, rows: tuple[Row, ...]) -> tuple[Home, ...]:
    """Every distinct home, checked, in the order a reply shows them (out of bounds last)."""
    checked = []
    for group in join(rows):
        status, unknown, misses = check(q, group)
        key = f"home/{listing_key(group[0])}"
        checked.append(Home(key=key, offers=group, status=status, unknown=unknown, misses=misses))
    shown = sorted((h for h in checked if h.status != "out"), key=_Order(q))
    return (*shown, *(h for h in checked if h.status == "out"))
