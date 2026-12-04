"""The text reply for homes: a header with counts, the summary, rows and a source line."""

from datetime import timedelta

from hearth.daemon.offer_refusals import _TTL_S as REFUSAL_MEMORY_S
from hearth.offers.cars.contracts import Row
from hearth.offers.cars.render_text import _text
from hearth.offers.homes.addresses import NAMES
from hearth.offers.homes.analysis import features, number, offer, per_sqft, price, span, text
from hearth.offers.homes.buildings import shown
from hearth.offers.homes.contracts import Home, HomeQuery, HomeReport
from hearth.offers.homes.normalize import feature_match
from hearth.offers.homes.summary import summary_line, usd
from hearth.output.reply_text import _delimiters
from hearth.tools.caller import words

_MAX_CHARS = 6000
_SHOWN_FEATURES = 3


def _span(row: Row, field: str, unit: str) -> str | None:
    found = span(row, field)
    if found is None:
        return None
    low, high = (f"{v.normalize():,f}" for v in found)
    if field == "beds" and found[0] == found[1] == 0:
        return "studio"
    return f"{low}{'' if low == high else '-' + high} {unit}"


def _place(row: Row, offers: tuple[Row, ...]) -> str:
    street = text(row, "address") or ""
    unit = text(row, "unit")
    building = next((name for r in offers if (name := text(r, "building"))), None)
    where = f"{street} #{unit}" if unit else street
    if building and building.casefold() not in where.casefold():
        where = f"{building}, {where}"
    town = " ".join(filter(None, (text(row, "city"), text(row, "zip"))))
    return _text(f"{where}, {town}" if town else where)


def _offer(q: HomeQuery, row: Row) -> str:
    amount = price(row)
    if amount is None:
        return ""
    per = "/mo" if q.kind == "rent" else ""
    source = NAMES.get(row.refs[0].source, row.refs[0].source)
    link = text(row, "listing_url") or row.refs[0].url
    if text(row, "price_basis") == "from":
        top = number(row, "price_high_usd")
        label = f"from {usd(amount)}{per}" + (f" (to {usd(top)})" if top else "")
        label += " building, all sizes" if text(row, "price_scope") else " building"
    else:
        label = f"{'sold ' if q.sold else ''}{usd(amount)}{per}"
    return f"{label} [{source}](<{link}>)"


def _dates(q: HomeQuery, row: Row) -> str | None:
    if q.sold:
        return f"sold {day}" if (day := text(row, "sold_on")) else None
    if day := text(row, "listed_on"):
        return f"listed {day}"
    days = number(row, "days_on_site")
    source = NAMES.get(row.refs[0].source, row.refs[0].source)
    return None if days is None else f"{int(days)} days on {source}"


def _features(q: HomeQuery, offers: tuple[Row, ...]) -> str | None:
    shown = features(offers)
    picked = [label for label in shown if any(feature_match(f, (label,)) for f in q.features)]
    picked = picked or ([] if q.features else list(shown[:_SHOWN_FEATURES]))
    return ", ".join(_text(label) for label in picked[:_SHOWN_FEATURES]) or None


def _stated(rows: tuple[Row, ...], field: str, unit: str) -> str | None:
    """A fact from the pricing offer, else from the first other offer that states it."""
    return next(filter(None, (_span(row, field, unit) for row in rows)), None)


def home_line(q: HomeQuery, index: int | str, home: Home) -> str:
    chosen = offer(home.offers, q.beds)
    # The other sites' offers; a price over every unit size goes last.
    others = sorted(
        (row for row in home.offers if row is not chosen),
        key=lambda row: text(row, "price_scope") is not None,
    )
    ordered = (chosen, *others)
    rate = per_sqft(chosen)
    parts = [
        f"{index}. {_place(chosen, home.offers)}",
        _stated(ordered, "beds", "bd"),
        _stated(ordered, "baths", "ba"),
        _stated(ordered, "sqft", "sqft"),
        " · ".join(_offer(q, row) for row in ordered[:4]),
        f"${rate:,}/sqft" if rate is not None and q.kind == "sale" else None,
        _features(q, home.offers),
        # Days listed from whichever site states them (2026-11-26: 1 text row in 10 had them).
        next(filter(None, (_dates(q, row) for row in ordered)), None),
        "not checked: " + ", ".join(home.unknown) if home.status == "unchecked" else None,
    ]
    return " · ".join(part for part in parts if part)


def _beds(beds: tuple[int | None, int | None]) -> str:
    low, high = beds[0] or 0, beds[1]
    if high is None:
        return f"{low}+ bd"
    return f"{low} bd" if low == high else f"{low}-{high} bd"


def _asked(q: HomeQuery) -> str:
    kind = "Homes for rent" if q.kind == "rent" else ("Sold homes" if q.sold else "Homes for sale")
    bits = [kind, q.place.label + (f" +{q.radius_mi} mi" if q.radius_mi else "")]
    if q.beds:
        bits.append(_beds(q.beds))
    if q.baths is not None:
        bits.append(f"{q.baths.normalize()}+ ba")
    if q.price:
        low, high = q.price
        bits.append(
            f"{usd(low)} to {usd(high)}"
            if low and high
            else (f"up to {usd(high)}" if high else f"from {usd(low or 0)}")
        )
    bits.extend(q.features)
    return " · ".join(bits)


def _nothing(q: HomeQuery, report: HomeReport) -> str:
    """The first line when no site gave a listing: each site's reason, plainly."""
    parts = []
    for item in report.coverage:
        if item.status == "skipped":
            continue
        name = NAMES.get(item.source, item.source)
        if item.status in {"refused", "paywall"} and item.read_at is not None:
            until = (item.read_at + timedelta(seconds=REFUSAL_MEMORY_S)).strftime("%H:%M UTC")
            parts.append(
                f"{name} refused ({item.reason.rstrip('.')}; not asked again until {until})"
            )
        else:
            parts.append(f"{name}: {item.reason.rstrip('.')}")
    asked = "; ".join(parts) or "no site could be asked for this place"
    return f"{_asked(q)}: no listing was read. Every site asked refused or gave nothing: {asked}."


def header(q: HomeQuery, report: HomeReport) -> str:
    if report.listings == 0:
        return _nothing(q, report)
    inside = sum(h.status == "in" for h in report.homes)
    unchecked = sum(h.status == "unchecked" for h in report.homes)
    line = (
        f"{_asked(q)}: {report.listings} listings read · {len(report.homes)} distinct homes"
        f" · {inside} in bounds · {unchecked} could not be checked"
    )
    if report.window:
        line += f" · sold {report.window[0]} to {report.window[1]}"
    if q.place.hood and report.asked:
        ways: dict[str, list[str]] = {}
        for site, how in report.asked:
            ways.setdefault(how, []).append(NAMES.get(site, site))
        line += " · asked by " + "; ".join(f"{how}: {', '.join(s)}" for how, s in ways.items())
    if report.settled:
        pages = sum(count for _, count in report.settled)
        said = ", ".join(f"{count} {answer}" for answer, count in report.settled)
        line += f" · features read on {pages} listing page{'s' if pages != 1 else ''}: {said}"
    return line


def source_line(report: HomeReport) -> str:
    parts = [
        f"{NAMES.get(s.source, s.source)} {s.rows} rows, {s.in_bounds} in bounds"
        for s in report.sources
        if s.rows
    ]
    counted = {s.source for s in report.sources if s.rows}
    for item in report.coverage:
        if item.source in counted or item.status == "ok":
            continue
        name = NAMES.get(item.source, item.source)
        if item.status == "skipped":
            parts.append(f"{name} {item.reason[:1].lower()}{item.reason[1:].rstrip('.')}")
            continue
        verb = "refused" if item.status in {"refused", "paywall"} else "gave nothing"
        parts.append(f"{name} {verb}: {item.reason.rstrip('.')}")
    return "Sources: " + " · ".join(dict.fromkeys(parts)) if parts else "Sources: none read"


def _rows(q: HomeQuery, report: HomeReport) -> list[str]:
    """Shown homes in order; a unit follows the building it was placed under, indented."""
    rows = []
    for i, (home, units) in enumerate(shown(report.homes, q.limit), start=1):
        rows.append(home_line(q, i, home))
        rows.extend("   ↳ " + home_line(q, f"{i}.{k}", u) for k, u in enumerate(units, start=1))
    return rows


def render(q: HomeQuery, report: HomeReport, *, max_chars: int = _MAX_CHARS) -> str:
    lines = [header(q, report)]
    if line := summary_line(q, report.homes):
        lines.append(line)
    rows = _rows(q, report)
    tail = source_line(report)
    opening, closing = _delimiters("home source observations")
    body: list[str] = []
    budget = max_chars - sum(len(x) + 1 for x in (*lines, opening, closing, tail)) - 80
    for row in rows:
        if budget - len(row) - 1 < 0:
            break
        body.append(row)
        budget -= len(row) + 1
    if len(body) < len(rows):
        body.append(
            f"({len(rows) - len(body)} more rows left out{words('', '; use --json for every row')})"
        )
    if body:
        lines.extend((opening, *body, closing))
    else:
        lines.append("No home inside or near the asked bounds was read.")
    lines.append(tail)
    return "\n".join(lines)
