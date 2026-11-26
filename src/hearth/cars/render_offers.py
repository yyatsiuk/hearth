"""One-line retail and auction offers with their attributed price links."""

from hearth.cars.contracts import Claim, Ref, Row
from hearth.cars.render_text import _source, _text, _value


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
    parts = [
        " ".join(values(k) for k in ("year", "make", "model")),
        *dict.fromkeys(offers),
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
    fields = _fields(row)

    def value(field: str) -> str:
        return _values(fields, field)

    outcome = next(
        (
            (label, value(field))
            for field, label in (
                ("sold_price_usd", "Sold for"),
                ("high_bid_usd", "Bid to"),
                ("current_bid_usd", "Current bid"),
            )
            if field in fields
        ),
        ("Price", "not stated"),
    )
    label = value("sale_label") if "sale_label" in fields else outcome[0]
    heading = " ".join(value(k) for k in ("year", "make", "model"))
    if "trim" in fields:
        heading += f" {value('trim')}"
    if links := fields.get("listing_url"):
        heading = f"[{heading}](<{links[0].value}>)"
    seller = value("venue") if "venue" in fields else _source(row.refs[0].source)
    date_label = "end date" if outcome[0] in {"Sold for", "Bid to"} else "auction date"
    details = (
        f"{label} {outcome[1]}",
        value("reserve_label") if "reserve_label" in fields else "reserve not stated",
        f"{date_label} {value('event_date')}",
        seller,
        f"mileage {value('miles')}",
        f"location {value('location')}",
        f"VIN {value('vin')}",
        f"title {value('title_label')}",
        f"damage {value('primary_damage') if 'primary_damage' in fields else value('damage')}",
    )
    return "- " + " · ".join((heading, *details))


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
