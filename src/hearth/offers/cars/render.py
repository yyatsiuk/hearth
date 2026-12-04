"""Render a bounded, attributed view of a normalized car report."""

from collections import Counter
from hashlib import blake2s

from hearth.offers.cars.analysis.ask_summary import ask_summary
from hearth.offers.cars.analysis.evidence import claims, number
from hearth.offers.cars.analysis.presentation import render_market
from hearth.offers.cars.compare_gaps import render_compare
from hearth.offers.cars.contracts import CarQuery, Report
from hearth.offers.cars.history.display import HistoryReport, render_history
from hearth.offers.cars.marketplaces.location_counts import LocationReport
from hearth.offers.cars.marketplaces.summary import refused_names, retail_receipts, source_lines
from hearth.offers.cars.model_variants import base_note
from hearth.offers.cars.render_evidence import _Citations, _comparison, _coverage_line, _row_lines
from hearth.offers.cars.render_offers import (
    card_fields,
    card_prices,
    offer_lines,
    retail_lines,
    sold_window,
    value_legend,
)
from hearth.offers.cars.render_recalls import campaigns, render_recalls
from hearth.offers.cars.render_text import _text
from hearth.output.reply_text import _delimiters
from hearth.tools.caller import words


def _compact_retail(report: Report, q: CarQuery) -> bool:
    return (
        q.kind == "listings"
        and q.effective_market in {"new", "used"}
        and q.effective_state == "active"
        and (bool(report.rows) or retail_receipts(report))
        and all(
            row.kind == "listing" and {"ask_usd", "listing_url"} <= {c.field for c in row.claims}
            for row in report.rows
        )
    )


def _header(report: Report, q: CarQuery, shown: int) -> str:
    unit = "records"
    if q.kind == "compare":
        unit = "vehicles"
    elif q.kind == "listings":
        unit = "offers"
    elif q.effective_topic == "median":
        unit = "comparables"
    elif q.effective_topic == "price":
        unit = "offers"
    if _compact_retail(report, q):
        unchecked = sum(any(c.field == "unchecked_bound" for c in r.claims) for r in report.rows)
        grouped = any(
            row.key.startswith("vin/") or any(c.field == "offer_join" for c in row.claims)
            for row in report.rows
        )
        unit = "cars" if grouped else "vehicles"
        price_count = ""
        if grouped:
            offers = sum(len(card_prices(row, card_fields(row))) for row in report.rows)
            if offers != report.eligible:
                price_count = f" · {offers:,} price offers"
        refused = refused_names(report)
        bounds = sorted(
            {str(c.value) for row in report.rows for c in claims(row, "unchecked_bound")}
        )
        delivered = q.zip and any(
            c.value == "delivered" for row in report.rows for c in claims(row, "fulfillment")
        )
        search_origin = (
            isinstance(report, LocationReport)
            and report.location_counts
            and report.location_counts.search_from_zip
        )
        label = (
            f"{unit} with a listed asking price"
            if unchecked or delivered or search_origin
            else f"verified {unit}"
        )
        counts = (
            report.location_counts.description(q.zip)
            if isinstance(report, LocationReport) and report.location_counts
            else f"{report.eligible - unchecked:,} in bounds · {unchecked:,} unchecked"
        )
        return (
            f"Showing {shown:,} of {report.eligible:,} {label}"
            f" · {counts}"
            + (f" ({', '.join(map(_text, bounds))})" if bounds else "")
            + price_count
            + (f" · {refused} refused" if refused else "")
        )
    header = f"Showing {shown:,} of {report.eligible:,} verified {unit}"
    if q.kind == "compare" and shown == 1:
        reads = {(ref.source, ref.url, ref.read_at) for ref in report.rows[0].refs}
        if len(reads) > 1:
            header += f" · {len(reads)} platform observations"
    return header


def _shortened(report: Report, q: CarQuery, shown: int, wanted: int) -> str:
    """How many rows the size budget cut, and the one call that shows the next ones."""
    cut = f": {wanted - shown:,} of {wanted:,} rows did not fit" if shown < wanted else ""
    following = report.rows[shown] if shown < len(report.rows) else None
    asks = [a for c in claims(following, "ask_usd") if (a := number(c, "USD"))] if following else []
    # Price order (the default) pages by price; any other order has no band to continue from.
    if shown and asks and q.sort in {None, "price"} and _compact_retail(report, q):
        band = words(
            f"limit {shown}, min_price {int(min(asks))}",
            f"--limit {shown} --min-price {int(min(asks))}",
        )
        return f"Reply shortened{cut}. Next price band: {band}."
    return f"Reply shortened{cut}." + words("", f" All {report.eligible:,} with --json.")


def _reply(
    report: Report,
    q: CarQuery,
    shown: int,
    coverage: list[str],
    *,
    clipped: bool,
    wanted: int = 0,
) -> str:
    cites = _Citations()
    rows = report.rows[:shown]
    if q.kind == "listings" and any(r.kind == "lot" for r in rows):
        content = offer_lines(rows)
    elif q.kind == "compare" and len(rows) > 1 and all(r.kind in {"listing", "lot"} for r in rows):
        content = _comparison(rows, cites)
    elif _compact_retail(report, q):
        # One line on every in-bounds car found, before the shown subset of them.
        summary = ask_summary(report.rows)
        content = [*([_text(summary)] if summary else []), *retail_lines(rows, q)]
    else:
        content = ["\n".join(_row_lines(row, cites)) for row in rows]
    if q.kind == "listings" and (legend := value_legend(report.rows, q)):
        content.append(legend)
    if _compact_retail(report, q):
        total = sum(count for _, count in report.excluded)
        reasons = "".join(f" · {count:,} {_text(reason)}" for reason, count in report.excluded)
        unit = "source row" if total == 1 else "source rows"
        content.append(f"Excluded {total:,} {unit}{reasons}")
    elif report.excluded:
        content.append(
            "Excluded · "
            + " · ".join(f"{count:,} {_text(reason)}" for reason, count in report.excluded)
        )
    content.extend(coverage)
    content.extend(cites.lines())
    lines = [_header(report, q, shown)]
    window = sold_window(report.rows) if q.effective_state == "sold" else None
    if q.kind == "listings" and window:
        lines[0] += f" · {window}"
    if report.rows and q.kind == "listings" and not _compact_retail(report, q):
        lines.append(f"{sum(c.status == 'refused' for c in report.coverage)} sources refused.")
    if not report.rows and not _compact_retail(report, q):
        attempts = tuple(c for c in report.coverage if c.status != "skipped")
        refused = sum(c.status == "refused" for c in attempts)
        lines.append(
            f"{len(attempts)} source reads · {refused} refused · No usable rows from these reads."
        )
    if clipped:
        lines.append(_shortened(report, q, shown, wanted))
    if content:
        body = "\n".join(content)
        # The boundary is deterministic for offline evaluation and cannot be closed by a field.
        token = blake2s(body.encode(), digest_size=16).hexdigest()
        opening, closing = _delimiters("car source observations", token)
        lines.extend((opening, body, closing))
    return "\n".join(lines)


def render(report: Report, q: CarQuery, *, max_chars: int = 6000) -> str:
    """Fit complete rows with their citations and price terms into the text budget."""
    if report.message:
        return report.message if len(report.message) <= max_chars else ""
    if q.kind == "facts" and q.effective_topic == "recalls" and campaigns(report):
        return render_recalls(report, q, max_chars=max_chars)
    if isinstance(report, HistoryReport):
        return render_history(report, q, max_chars=max_chars)
    if q.kind == "compare":
        return render_compare(report, q, max_chars=max_chars)
    if q.effective_topic == "fair" and report.rows and report.rows[0].kind == "listing":
        return render_market(report, q, max_chars=max_chars)
    return _bounded(report, q, max_chars=max_chars)


def _bounded(report: Report, q: CarQuery, *, max_chars: int) -> str:
    wanted = min(report.shown, q.limit, len(report.rows))
    read_counts = Counter(item.source for item in report.coverage)
    coverage = list(
        dict.fromkeys(
            _coverage_line(item, include_url=read_counts[item.source] > 1)
            for item in report.coverage
        )
    )
    if _compact_retail(report, q):
        coverage = source_lines(report, base_note(q.model) if q.model else None)
    elif not coverage:
        coverage = ["Source total unknown"]
    for shown in range(wanted, -1, -1):
        reply = _reply(report, q, shown, coverage, clipped=shown < wanted, wanted=wanted)
        if len(reply) <= max_chars:
            return reply
    for end in range(len(coverage) - 1, -1, -1):
        reply = _reply(report, q, 0, coverage[:end], clipped=True, wanted=wanted)
        if len(reply) <= max_chars:
            return reply
    # For pathological budgets, return a complete header or nothing, never a partial claim.
    header = _header(report, q, 0)
    return header if len(header) <= max_chars else ""
