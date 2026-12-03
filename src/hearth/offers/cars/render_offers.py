"""One-line retail and auction offers with their attributed price links."""

from decimal import Decimal

from hearth.offers.cars.analysis.asking_fit import MARKET_CAVEAT
from hearth.offers.cars.analysis.selection import listing_anchor
from hearth.offers.cars.contracts import CarQuery, Claim, Ref, Row, _public_url
from hearth.offers.cars.render_text import _source, _text, _value

_CARD_FIELDS = (
    ("trim", "trim"),
    ("location", "location"),
    ("distance_mi", "distance"),
    ("seller_type", "seller"),
    ("days_listed", "days listed"),
    ("drop_usd", "price drop"),
    ("deal_label", "deal label"),
    ("vin", "VIN"),
    ("miles", "mileage"),
)
_BOUND_ORDER = {
    name: index
    for index, name in enumerate(("condition", "trim", "VIN", "asking price", "mileage"))
}


def _offer_anchor(row: Row, claim: Claim) -> Ref | None:
    for root in row.refs:
        if any(
            ref.source == root.source
            and ref.url == root.url
            and ref.read_at == root.read_at
            and ref.locator.startswith(root.locator)
            for ref in claim.refs
        ):
            return root
    return None


def _fields(row: Row) -> dict[str, list[Claim]]:
    fields: dict[str, list[Claim]] = {}
    for c in row.claims:
        fields.setdefault(c.field, []).append(c)
    return fields


def _values(fields: dict[str, list[Claim]], field: str) -> str:
    return (
        " / ".join(dict.fromkeys(_value(c) for c in fields.get(field, ()) if c.value != "unknown"))
        or "not stated"
    )


def _listing_line(row: Row) -> str:
    fields = _fields(row)

    def values(field: str) -> str:
        return _values(fields, field)

    offers = []
    for link in fields.get("listing_url", ()):
        anchor = _offer_anchor(row, link)
        if not anchor:
            continue
        origin = next(
            (
                str(c.value)
                for c in fields.get("origin_platform", ())
                if _offer_anchor(row, c) == anchor
            ),
            None,
        )
        name = _text(origin) if origin else _source(anchor.source)
        asks = [_value(c) for c in fields.get("ask_usd", ()) if _offer_anchor(row, c) == anchor]
        if asks:
            note = " via AutoTempest" if origin and anchor.source == "autotempest" else ""
            offers.append(f"[{name} {' / '.join(dict.fromkeys(asks))}](<{link.value}>){note}")
    notes = [values(field) for field in ("market_value_tag", "offer_join") if field in fields]
    parts = [
        " ".join(values(k) for k in ("year", "make", "model")),
        *dict.fromkeys(offers),
        *notes,
        f"trim {values('trim')}",
        f"mileage {values('miles')}",
        f"VIN {values('vin')}",
        f"location {values('location')}",
        "distance not stated"
        if any(" mi from " in str(c.value) for c in fields.get("unchecked_bound", ()))
        else f"distance {values('distance_mi')}",
        f"seller {values('seller_type')}",
        f"days listed {values('days_listed')}",
        f"deal {values('deal_label')}",
    ]
    return "- " + " · ".join(parts)


def _auction_line(row: Row) -> str:
    fields = card_fields(row)
    outcome = next(
        (
            (label, _values(fields, field))
            for field, label in (
                ("sold_price_usd", "Sold for"),
                ("high_bid_usd", "Bid to"),
                ("current_bid_usd", "Current bid"),
            )
            if field in fields
        ),
        None,
    )
    heading = (
        _values(fields, "auction_title")
        if "auction_title" in fields
        else " ".join(_values(fields, k) for k in ("year", "make", "model", "trim") if k in fields)
    )
    if links := fields.get("listing_url"):
        heading = f"[{heading}](<{links[0].value}>)"
    seller = _values(fields, "venue") if "venue" in fields else _source(row.refs[0].source)
    labels = (
        ("reserve_label", ""),
        ("event_date", ""),
        ("miles", ""),
        ("location", ""),
        ("vin", "VIN "),
        ("title_label", "title "),
        ("primary_damage" if "primary_damage" in fields else "damage", "damage "),
    )
    details = [f"{prefix}{_values(fields, field)}" for field, prefix in labels if field in fields]
    if "reserve_label" in fields and details[0].casefold() == "reserve not met":
        details[0] = "Reserve not met"
    if outcome:
        label = _values(fields, "sale_label") if "sale_label" in fields else outcome[0]
        # Cars & Bids marks a sale agreed after the auction ended as "Sold After for".
        if label.casefold() == "sold after for":
            label = "Sold after the auction ended for"
        details.insert(0, f"{label} {outcome[1]}")
    return "- " + " · ".join((heading, *details, seller))


def offer_lines(rows: tuple[Row, ...]) -> list[str]:
    exact: list[str] = []
    unknown: list[str] = []
    labels: dict[str, None] = {}
    for row in rows:
        line = _auction_line(row) if row.kind == "lot" else _listing_line(row)
        unchecked = tuple(str(c.value) for c in row.claims if c.field == "unchecked_bound")
        if unchecked:
            labels.update(dict.fromkeys(unchecked))
            unknown.append(line)
        else:
            exact.append(line)
    if unknown:
        return [*exact, "Could not be checked against " + ", ".join(map(_text, labels)), *unknown]
    return exact


def _stated(claim: Claim) -> bool:
    return not isinstance(claim.value, str) or claim.value.strip().casefold() not in {
        "",
        "unknown",
        "not stated",
    }


def card_fields(row: Row) -> dict[str, list[Claim]]:
    fields: dict[str, list[Claim]] = {}
    for claim in row.claims:
        if _stated(claim):
            fields.setdefault(claim.field, []).append(claim)
    return fields


def _card_source(anchor: Ref, fields: dict[str, list[Claim]], row: Row) -> tuple[str, str]:
    platform = next(
        (_value(c) for c in fields.get("origin_platform", ()) if listing_anchor(row, c) == anchor),
        None,
    )
    via = " via AutoTempest" if platform and anchor.source == "autotempest" else ""
    return platform or _source(anchor.source), via


def card_prices(row: Row, fields: dict[str, list[Claim]]) -> list[str]:
    offers: dict[str, None] = {}
    for link in fields.get("listing_url", ()):
        if not isinstance(link.value, str) or (anchor := listing_anchor(row, link)) is None:
            continue
        try:
            url = _public_url(link.value)
        except ValueError:
            continue
        prices = dict.fromkeys(
            _value(c) for c in fields.get("ask_usd", ()) if listing_anchor(row, c) == anchor
        )
        if prices:
            name, via = _card_source(anchor, fields, row)
            if any(
                c.value == "delivered" and _card_anchor(row, c) == anchor
                for c in fields.get("fulfillment", ())
            ):
                fee = next(
                    (
                        _value(c)
                        for c in fields.get("delivery_fee_usd", ())
                        if _card_anchor(row, c) == anchor
                    ),
                    None,
                )
                destinations = list(
                    dict.fromkeys(
                        _value(c)
                        for c in fields.get("shipping_destination", ())
                        if _card_anchor(row, c) == anchor
                    )
                )
                scope = (
                    f" to {' / '.join(destinations)}"
                    if destinations
                    else ", destination unconfirmed"
                )
                via += (
                    f" · delivered ({fee} delivery{scope})"
                    if fee
                    else " · delivered (shipping fee unknown)"
                )
            offers[f"[{name} {' / '.join(prices)}](<{url}>){via}"] = None
    return list(offers)


def _card_distances(items: list[Claim]) -> str:
    rendered = (
        f"about {round(c.value):,} mi (city centre)"
        if c.qualifier == "city centre" and isinstance(c.value, (int, Decimal))
        else _value(c)
        for c in items
    )
    return " / ".join(dict.fromkeys(rendered))


def _card_locations(row: Row, locations: list[Claim], distances: list[Claim]) -> str:
    remaining = list(distances)
    places: list[str] = []
    for location in locations:
        root = _card_anchor(row, location)
        related = [
            c
            for c in remaining
            if c.refs == location.refs
            or (root is not None and c.qualifier != "city centre" and _card_anchor(row, c) == root)
        ]
        places.append(", ".join(filter(None, (_value(location), _card_distances(related)))))
        remaining = [c for c in remaining if c not in related]
    if remaining:
        places.append(_card_distances(remaining))
    return " / ".join(dict.fromkeys(places))


def _card_line(row: Row, fields: dict[str, list[Claim]], q: CarQuery) -> str:
    def values(name: str) -> str:
        return " / ".join(dict.fromkeys(_value(c) for c in fields.get(name, ())))

    heading = " ".join(filter(None, map(values, ("year", "make", "model", "trim"))))
    distance_key = "checked_distance_mi" if q.zip else "distance_mi"
    location = _card_locations(row, fields.get("location", []), fields.get(distance_key, []))
    days = " / ".join(
        dict.fromkeys(_value(c).removesuffix(" days") for c in fields.get("days_listed", ()))
    )
    drop, vin = values("drop_usd"), values("vin")
    pieces = (
        heading,
        *card_prices(row, fields),
        values("market_value_tag"),
        values("offer_join"),
        values("miles"),
        location,
        values("seller_type"),
        f"{days} days listed" if days else "",
        f"{drop} drop" if drop else "",
        values("deal_label"),
        f"VIN {vin}" if vin else "",
    )
    return "- " + " · ".join(filter(None, pieces))


def _missing_fields(missing: dict[str, set[str]]) -> str:
    absent = set().union(*missing.values()) if missing else set()
    fields = ", ".join(label for key, label in _CARD_FIELDS if key in absent)
    sources = [name for name, keys in missing.items() if keys]
    # Beyond a pair of publishers the union of omitted fields no longer identifies a source.
    attribution = f" ({', '.join(sources)})" if len(sources) <= 2 else ""
    return f"{fields} not stated on every card{attribution}" if fields else ""


def _card_anchor(row: Row, claim: Claim) -> Ref | None:
    if root := listing_anchor(row, claim):
        return root
    # A structured/visible merge may add claims without adding the visible card's root.
    reads = {(ref.source, ref.url, ref.read_at) for ref in claim.refs}
    candidates = [ref for ref in row.refs if (ref.source, ref.url, ref.read_at) in reads]
    return candidates[0] if len(candidates) == 1 else None


def retail_lines(rows: tuple[Row, ...], q: CarQuery) -> list[str]:
    checked: list[str] = []
    unchecked: list[str] = []
    unknown: dict[str, None] = {}
    missing: dict[str, set[str]] = {}
    value_sorted = q.sort == "value" and any(
        c.field == "market_value_tag" for row in rows for c in row.claims
    )
    for row in rows:
        fields = card_fields(row)
        for anchor in row.refs:
            source, _ = _card_source(anchor, fields, row)
            absent = missing.setdefault(source, set())
            absent.update(
                key
                for key, _ in _CARD_FIELDS
                if not any(_card_anchor(row, c) == anchor for c in fields.get(key, ()))
            )
        line = _card_line(row, fields, q)
        flags = fields.get("unchecked_bound", ())
        if value_sorted and flags:
            checked.append(line + " · unchecked " + ", ".join(_value(flag) for flag in flags))
        else:
            (unchecked if flags else checked).append(line)
            unknown.update(dict.fromkeys(_value(flag) for flag in flags))
    if unchecked:
        note = " (one or more per car)" if len(unknown) > 1 else ""
        bounds = ", ".join(
            sorted(unknown, key=lambda name: _BOUND_ORDER.get(name, len(_BOUND_ORDER)))
        )
        checked.extend(("Could not be checked against " + bounds + note, *unchecked))
    location_note = ""
    if "location" in missing.get("Lithia", set()):
        missing["Lithia"].difference_update(("location", "distance_mi"))
        location_note = "Lithia: location not on the card"
    legend = [location_note, _missing_fields(missing)]
    if any(
        c.field == "condition" and c.qualifier == "search scope" for r in rows for c in r.claims
    ):
        legend.append("condition from the search scope")
    if any(
        c.field == "ask_usd" and c.qualifier == "USD assumed from the platform"
        for r in rows
        for c in r.claims
    ):
        legend.append("USD assumed from the platform")
    if q.zip and any(
        c.field == "fulfillment" and c.value == "delivered" for r in rows for c in r.claims
    ):
        legend.append(f"delivery offers can be outside ZIP {q.zip}; confirm shipping to this ZIP")
    if note := " · ".join(filter(None, legend)):
        checked.append(note)
    return checked


def value_legend(rows: tuple[Row, ...], q: CarQuery) -> str:
    fields = [card_fields(row) for row in rows]
    accuracy = tuple(
        dict.fromkeys(_value(c) for card in fields for c in card.get("market_accuracy", ()))
    )
    if not accuracy and q.sort != "value":
        return ""
    count = sum("market_value_tag" in card for card in fields)
    notes = [f"{count:,} ranked · {len(rows) - count:,} could not be ranked"]
    if any("market_trim_default" in card for card in fields):
        notes.append("unknown or rare trims priced at the sample's mix of trims")
    if accuracy:
        notes.extend((*accuracy, MARKET_CAVEAT))
    return " · ".join(("Market estimates", *notes))


def sold_window(rows: tuple[Row, ...]) -> str | None:
    """The dates the sold lots cover, so a caller knows the period it has."""
    sold = [
        row
        for row in rows
        if any(c.field == "auction_state" and c.value == "sold" for c in row.claims)
    ]
    days = sorted({str(c.value) for row in sold for c in row.claims if c.field == "event_date"})
    if not days:
        return None
    window = f"sold {days[0]}" if len(days) == 1 else f"sold {days[0]} to {days[-1]}"
    undated = sum(not any(c.field == "event_date" for c in row.claims) for row in sold)
    return f"{window} ({undated} undated)" if undated else window
