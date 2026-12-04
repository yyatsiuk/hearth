"""Compact fair-price replies and comparison tables over attributed rows."""

from dataclasses import dataclass
from dataclasses import field as dc_field
from datetime import datetime
from hashlib import blake2s
from zoneinfo import ZoneInfo

from hearth.offers.cars.contracts import CALLER_SOURCE, CarQuery, Claim, Coverage, Ref, Report, Row
from hearth.offers.cars.render_text import _source, _text, _value
from hearth.output.reply_text import _delimiters
from hearth.tools.caller import words

from .asking_fit import MARKET_CAVEAT
from .evidence import amount_field, claims

_PACIFIC = ZoneInfo("America/Los_Angeles")
_OBSERVED = {"empty", "error", "not_found", "paywall", "refused", "skipped", "unsupported"}


@dataclass(slots=True)
class _Sources:
    seen: dict[tuple[str, str, datetime], int] = dc_field(default_factory=dict)

    def cite(self, refs: tuple[Ref, ...]) -> str:
        numbers = tuple(
            dict.fromkeys(
                self.seen.setdefault((ref.source, ref.url, ref.read_at), len(self.seen) + 1)
                for ref in refs
                if ref.source != CALLER_SOURCE
            )
        )
        return " [" + ",".join(map(str, numbers)) + "]" if numbers else ""

    def links(self) -> tuple[str, ...]:
        return tuple(
            f"[{i}] {_source(source)} · {time.astimezone(_PACIFIC).date()} · <{url}>"
            for (source, url, time), i in self.seen.items()
        )


def _items(row: Row, *fields: str) -> tuple[Claim, ...]:
    unique: dict[tuple[str, str], Claim] = {}
    for field in fields:
        for value in claims(row, field):
            key = (value.field, _value(value))
            old = unique.get(key)
            unique[key] = (
                old.model_copy(update={"refs": tuple(dict.fromkeys((*old.refs, *value.refs)))})
                if old
                else value
            )
    return tuple(unique.values())


def _show(row: Row, *fields: str, sources: _Sources | None = None) -> str:
    return " / ".join(
        _value(claim).replace("|", r"\|") + (sources.cite(claim.refs) if sources else "")
        for claim in _items(row, *fields)
    )


def _name(row: Row) -> str:
    return " ".join(filter(None, (_show(row, f) for f in ("year", "make", "model"))))


def _age(row: Row) -> str:
    age = _show(row, "days_listed")
    reduction = _show(row, "drop_usd")
    return " · ".join(
        filter(
            None,
            (
                f"{age} listed" if age else "",
                f"{reduction} drop" if reduction else _show(row, "price_change_label"),
            ),
        )
    )


def _price(row: Row, sources: _Sources | None = None) -> str:
    field = amount_field(row)
    noun = {"ask_usd": "ask", "sold_price_usd": "confirmed sale", "current_bid_usd": "current bid"}
    if chosen := _items(row, "subject_ask_usd"):
        value = _show(row, "subject_ask_usd", sources=sources)
        return f"{value} {chosen[0].qualifier or 'ask'}"
    value = _show(row, field, sources=sources)
    return f"{value} {noun[field]}" if value else ""


def _difference(row: Row) -> str:
    amount = _show(row, "difference_usd")
    delta = _show(row, "difference_pct")
    amount = amount if amount.startswith("-") else "+" + amount
    delta = delta if delta.startswith("-") else "+" + delta
    return f"{amount} ({delta})"


def _counted(row: Row, unit: str) -> str:
    """The sample size with where it came from: "107 cars within 200 mi of ZIP 98101"."""
    return " ".join(filter(None, (_show(row, "unique_vehicles"), unit, _show(row, "sample_area"))))


def _typical(row: Row) -> str:
    low = _show(row, "market_typical_low_usd")
    high = _show(row, "market_typical_high_usd")
    error = _show(row, "market_typical_error_pct")
    return f"Typical range {low} to {high} · typical error about {error}"


def _sample(row: Row, sources: _Sources) -> list[str]:
    if expected := _show(row, "market_expected_usd", sources=sources):
        count = _counted(row, "distinct cars")
        lines = [f"Expected ask {expected} · {_difference(row)} vs expected · {count}"]
        lines.extend((_typical(row), _show(row, "sample_scope")))
        if adjustments := _show(row, "market_adjustments"):
            lines.append(adjustments)
        elif share := _show(row, "market_share_above_pct"):
            lines.append(
                f"Priced below {share} of comparable cars "
                "after adjusting for mileage, year and trim"
            )
        return [*lines, MARKET_CAVEAT]
    if middle := _show(row, "sample_median_usd", sources=sources):
        method = _show(row, "market_method")
        result = [
            f"{method} · {middle} · {_counted(row, 'comparables')} · {_difference(row)} vs median",
            _typical(row),
        ]
        if tier := _show(row, "market_tier"):
            result.append(f"{tier} · {_show(row, 'market_notes')}")
        elif scope := _show(row, "sample_scope"):
            result.append(scope)
        if amount_field(row) == "ask_usd":
            result.append(MARKET_CAVEAT)
        return result
    reason = _show(row, "verdict_reason")
    tiers = _show(row, "tier_counts")
    return [
        *((f"Missing evidence · {reason}",) if reason else ()),
        *((f"Comparable counts · {tiers}",) if tiers else ()),
    ]


def _coverage(coverage: tuple[Coverage, ...], *, with_links: bool) -> list[str]:
    first = tuple(
        f"{_source(c.source)} · {c.status}"
        + (f" · {_text(c.reason)}" if c.status in {"paywall", "refused"} else "")
        + (f" · <{c.url}>" if with_links else "")
        for c in coverage
        if c.status in _OBSERVED
    )
    return list(dict.fromkeys(first))


def _fair(report: Report, sources: _Sources) -> list[str]:
    if not report.rows or report.rows[0].kind not in {"listing", "lot"}:
        return ["Not enough comparables (0) · subject listing unavailable"]
    row = report.rows[0]
    heading = " · ".join(
        filter(
            None,
            (
                _name(row),
                _show(row, "trim"),
                _price(row),
                _show(row, "miles"),
            ),
        )
    )
    received = heading + sources.cite(row.refs)
    if any(ref.source == CALLER_SOURCE for claim in row.claims for ref in claim.refs):
        received += " · Caller-supplied inputs"
    if location := _show(row, "location", sources=sources):
        received += " · " + location
    terms = _show(row, "fee_basis", "tax_basis")
    if terms:
        received += " · " + terms
    details = " · ".join(
        filter(
            None,
            (
                _age(row),
                _show(row, "deal_label", sources=sources),
                _show(row, "title_label", "accident_label", sources=sources),
                _show(row, "red_flag", sources=sources),
            ),
        )
    )
    info = [_show(row, "market_position") or "Not enough comparables (0)", received]
    if details:
        info.append(details)
    info.extend(_sample(row, sources))
    if report.excluded:
        info.append(
            "Excluded · " + " · ".join(f"{n} {_text(reason)}" for reason, n in report.excluded)
        )
    return info


def _compare_position(row: Row, sources: _Sources) -> str:
    position = _show(row, "market_position", sources=sources)
    if expected := _show(row, "market_expected_usd"):
        low = _show(row, "market_typical_low_usd")
        high = _show(row, "market_typical_high_usd")
        summary = (
            f"{position} · {expected} expected · {_difference(row)} · typical range {low} to {high}"
        )
        details = _show(row, "market_adjustments")
        return " · ".join(filter(None, (summary, details, _counted(row, "cars"))))
    if median := _show(row, "sample_median_usd"):
        method = _show(row, "market_method")
        return f"{position} · {method} {median} · {_typical(row)} · {_counted(row, 'cars')}"
    return " · ".join(filter(None, (position, _show(row, "tier_counts"))))


def _compare(report: Report, q: CarQuery, sources: _Sources) -> list[str]:
    rows = report.rows[: q.limit]
    if not rows:
        return ["No verified comparison vehicles"]
    labels = (
        "VIN",
        "Price",
        "Mileage",
        "Year",
        "Trim",
        "Title / accident",
        "Days listed",
        "Platform label",
        "Market position",
        "Sources",
    )
    for row in rows:
        sources.cite(row.refs)
    columns = []
    for row in rows:
        title = _show(
            row,
            "title_label",
            "accident_label",
            "damage",
            "primary_damage",
            "red_flag",
            sources=sources,
        )
        terms = _show(row, "fee_basis", "tax_basis", sources=sources)
        if selling := _show(row, "selling_usd", sources=sources):
            terms = " · ".join(filter(None, (terms, f"{selling} published selling price")))
        columns.append(
            (
                _show(row, "vin"),
                " · ".join(filter(None, (_price(row, sources), terms))),
                _show(row, "miles"),
                _show(row, "year"),
                _show(row, "trim"),
                title,
                _show(row, "days_listed"),
                _show(row, "deal_label", sources=sources),
                _compare_position(row, sources),
                sources.cite(row.refs).strip(),
            )
        )
    headings = (
        "| Vehicle | "
        + " | ".join(
            " · ".join(filter(None, (_name(row), _source(row.refs[0].source) if row.refs else "")))
            or "Vehicle"
            for row in rows
        )
        + " |"
    )
    separator = "| " + " | ".join(("---",) * (len(rows) + 1)) + " |"
    scopes = tuple(
        dict.fromkeys(
            scope
            for row in rows
            if claims(row, "market_expected_usd") and (scope := _show(row, "sample_scope"))
        )
    )
    asks = any(
        amount_field(row) == "ask_usd" and claims(row, "market_typical_error_pct") for row in rows
    )
    return [
        headings,
        separator,
        *(
            f"| {label} | " + " | ".join(cell or "—" for cell in cells) + " |"
            for label, cells in zip(labels, zip(*columns, strict=True), strict=True)
        ),
        *scopes,
        *((MARKET_CAVEAT,) if asks else ()),
    ]


def _bounded_market(report: Report, q: CarQuery, shown: int, budget: int) -> str | None:
    sources = _Sources()
    compare = q.kind == "compare"
    header = f"Showing {shown} of {report.eligible} verified vehicles" if compare else "Fair price"
    visible = report.model_copy(update={"rows": report.rows[:shown]}) if compare else report
    lines = _compare(visible, q, sources) if compare else _fair(visible, sources)
    if compare and shown < min(report.eligible, q.limit):
        lines.insert(0, words("Reply shortened.", "Reply shortened. Use --json for all vehicles."))
    coverage = _coverage(report.coverage, with_links=compare)
    refused = [line for line in coverage if " · refused" in line or " · paywall" in line]
    optional = [line for line in coverage if line not in refused]
    citations = sources.links()
    ordered = (*citations, *refused, *optional)
    minimum = len(citations) if compare else min(1, len(citations))
    for end in range(len(ordered), minimum - 1, -1):
        omitted = len(ordered) - end
        suffix = (f"{omitted} source lines omitted",) if omitted else ()
        body = "\n".join((*lines, *ordered[:end], *suffix))
        token = blake2s(body.encode(), digest_size=16).hexdigest()
        opening, closing = _delimiters("car source observations", token)
        reply = "\n".join((header, opening, body, closing))
        if len(reply) <= budget:
            return reply
    return None


def render_market(report: Report, q: CarQuery, *, max_chars: int = 6000) -> str:
    """Format market reports while preserving the reader's untrusted-text boundary."""
    if report.message:
        return report.message if len(report.message) <= max_chars else ""
    count = min(report.shown, q.limit) if q.kind == "compare" else 0
    budget = max_chars if q.kind == "compare" else min(max_chars, 1500)
    for shown in range(count, -1, -1):
        if reply := _bounded_market(report, q, shown, budget):
            return reply
    text = "Reply exceeds the text budget."
    return text if len(text) <= budget else ""
