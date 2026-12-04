"""The `home_check` reply: where the asked price stands, the nearest comparables, sources."""

from typing import Any

from hearth.offers.cars.contracts import _exact_json
from hearth.offers.homes.check import ROUGH_BELOW, Standing, nearest
from hearth.offers.homes.check_service import CheckReport
from hearth.offers.homes.contracts import Home, HomeQuery
from hearth.offers.homes.export import Sources, home_data
from hearth.offers.homes.render import home_line, source_line
from hearth.offers.homes.summary import usd
from hearth.output.reply_text import _delimiters


def _query(report: CheckReport) -> HomeQuery:
    beds = (report.subject.beds, report.subject.beds)
    return HomeQuery(kind=report.ask.topic, place=report.place, beds=beds, limit=report.ask.limit)


def _asked(report: CheckReport) -> str:
    subject, per = report.subject, "/mo" if report.ask.topic == "rent" else ""
    bits = [
        "Rent check" if report.ask.topic == "rent" else "Price check",
        "studio" if subject.beds == 0 else f"{subject.beds} bd",
        f"{subject.baths.normalize()} ba" if subject.baths is not None else None,
        f"{subject.sqft:,} sqft" if subject.sqft else None,
        f"{usd(subject.price)}{per}" if subject.price is not None else "no price asked",
        report.place.label + (f" +{report.ask.radius_mi} mi" if report.ask.radius_mi else ""),
    ]
    return " · ".join(bit for bit in bits if bit)


def _standing(report: CheckReport) -> str:
    found: Standing = report.standing
    noun = "unit" if report.ask.topic == "rent" else "home"
    if not found.comparables:
        return f"No comparable {noun} was read in this place."
    count = len(found.comparables)
    lead = (found.position or "no asked price").capitalize()
    if found.rough:
        lead = f"Rough (fewer than {ROUGH_BELOW} comparables): {lead.lower()}"
    plural = "s" if count != 1 else ""
    line = (
        f"{lead}: {count} comparable {noun}{plural} · median {usd(found.median or 0)}"
        f" · middle half {usd(found.low or 0)} to {usd(found.high or 0)}"
        f" · from {usd(found.cheapest or 0)}"
    )
    if found.rate is not None and found.median_rate is not None:
        line += (
            f" · ${found.rate:,}/sqft against a median ${found.median_rate:,}/sqft"
            f" ({found.rated} with square feet)"
        )
    return line


def _left(found: Standing) -> str | None:
    if not found.left_out:
        return None
    return "Left out: " + ", ".join(f"{n} {why}" for why, n in found.left_out.items()) + "."


def _listing(report: CheckReport, q: HomeQuery) -> str | None:
    if report.listing_note:
        return f"Listing: {report.listing_note}; checked from the attributes given."
    if report.listing is None:
        return None
    home = Home(key="listing", offers=(report.listing,), status="in")
    return "Listing: " + home_line(q, "", home).removeprefix(". ")


def render_check(report: CheckReport) -> str:
    q = _query(report)
    lines = [_asked(report), _standing(report)]
    lines += [line for line in (_left(report.standing), _listing(report, q)) if line]
    rows = nearest(report.subject, report.standing.comparables, report.ask.limit)
    if rows:
        opening, closing = _delimiters("home source observations")
        body = [
            home_line(q, i, Home(key=row.key, offers=(row,), status="in"))
            for i, row in enumerate(rows, start=1)
        ]
        lines += ["Nearest comparables:", opening, *body, closing]
    search = report.search
    read = f"{search.listings} listings read · {len(search.homes)} distinct homes"
    lines.append(f"Comparables searched: {read}")
    lines.append(source_line(search))
    return "\n".join(lines)


def check_json(report: CheckReport) -> str:
    sources = Sources()
    found = report.standing
    data: dict[str, Any] = {
        "kind": "home_check",
        "topic": report.ask.topic,
        "place": report.place.label,
        "subject": {
            "beds": report.subject.beds,
            "baths": report.subject.baths,
            "sqft": report.subject.sqft,
            "price_usd": report.subject.price,
        },
        "position": found.position,
        "rough": found.rough,
        "comparables": {
            "count": len(found.comparables),
            "median_usd": found.median,
            "middle_half_usd": [found.low, found.high] if found.comparables else None,
            "cheapest_usd": found.cheapest,
            "price_per_sqft_usd": found.rate,
            "median_price_per_sqft_usd": found.median_rate,
            "with_square_feet": found.rated,
            "left_out": found.left_out,
        },
        "listing_note": report.listing_note,
    }
    if report.listing is not None:
        data["listing"] = home_data(
            Home(key="listing", offers=(report.listing,), status="in"), sources, None
        )
    data["nearest"] = [
        home_data(Home(key=row.key, offers=(row,), status="in"), sources, None)
        for row in nearest(report.subject, found.comparables, report.ask.limit)
    ]
    data["sources"] = sources.listed
    data["searched"] = {"listings": report.search.listings, "homes": len(report.search.homes)}
    return _exact_json({k: v for k, v in data.items() if v is not None})
