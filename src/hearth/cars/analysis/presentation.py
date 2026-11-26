"""Compact fair-price replies and comparison tables over attributed rows."""

from dataclasses import dataclass
from dataclasses import field as dc_field
from datetime import datetime
from hashlib import blake2s
from zoneinfo import ZoneInfo

from hearth.cars.contracts import CarQuery, Claim, Coverage, Ref, Report, Row
from hearth.cars.render_text import _source, _text, _value
from hearth.document_output import _delimiters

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
    value = _show(row, field, sources=sources)
    return f"{value} {noun[field]}" if value else ""


def _difference(row: Row, *, adjusted: bool = False) -> str:
    prefix = "adjusted_" if adjusted else ""
    amount = _show(row, prefix + "difference_usd")
    delta = _show(row, prefix + "difference_pct")
    if delta:
        amount = amount if amount.startswith("-") else "+" + amount
        delta = delta if delta.startswith("-") else "+" + delta
    return f"{amount} ({delta}) vs median"


def _sample(row: Row, sources: _Sources) -> list[str]:
    if middle := _show(row, "sample_median_usd", sources=sources):
        unit = "asking prices" if claims(row, "ask_usd") else "confirmed sales"
        low, high = (_show(row, f"sample_q{i}_usd") for i in (1, 3))
        result = [
            f"{_show(row, 'unique_vehicles')} comparables used · {unit} median {middle} · "
            f"IQR {low} to {high} · {_difference(row)}"
        ]
        if slope := _show(row, "mileage_slope_per_1000_usd"):
            result.append(
                f"Mileage fit · {slope}/1,000 mi · adjusted median "
                f"{_show(row, 'adjusted_median_usd')} · {_difference(row, adjusted=True)}"
                f" · {_show(row, 'mileage_adjustment')}"
            )
        elif explanation := _show(row, "mileage_adjustment"):
            result.append(f"Mileage adjustment unavailable · {explanation}")
        result.append(
            "Market range · within 5% of "
            + ("mileage-adjusted median" if claims(row, "adjusted_median_usd") else "sample median")
        )
        if tier := _show(row, "market_tier"):
            result.append(f"{tier} · {_show(row, 'market_notes')}")
        elif scope := _show(row, "sample_scope"):
            result.append(scope)
        return result
    reason = _show(row, "verdict_reason")
    tiers = _show(row, "tier_counts")
    return [
        *((f"Missing evidence · {reason}", "Mileage adjustment unavailable") if reason else ()),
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
                " · ".join(
                    filter(
                        None,
                        (
                            _show(row, "market_position", sources=sources),
                            _show(row, "market_tier", "unique_vehicles")
                            if claims(row, "sample_median_usd")
                            else _show(row, "tier_counts"),
                        ),
                    )
                ),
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
    return [
        headings,
        separator,
        *(
            f"| {label} | " + " | ".join(cell or "—" for cell in cells) + " |"
            for label, cells in zip(labels, zip(*columns, strict=True), strict=True)
        ),
    ]


def _bounded_market(report: Report, q: CarQuery, shown: int, budget: int) -> str | None:
    sources = _Sources()
    compare = q.kind == "compare"
    header = f"Showing {shown} of {report.eligible} verified vehicles" if compare else "Fair price"
    visible = report.model_copy(update={"rows": report.rows[:shown]}) if compare else report
    lines = _compare(visible, q, sources) if compare else _fair(visible, sources)
    if compare and shown < min(report.eligible, q.limit):
        lines.insert(0, "Reply shortened. Use --json for all vehicles.")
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
    count = min(report.shown, q.limit) if q.kind == "compare" else 0
    budget = max_chars if q.kind == "compare" else min(max_chars, 1500)
    for shown in range(count, -1, -1):
        if reply := _bounded_market(report, q, shown, budget):
            return reply
    text = "Reply exceeds the text budget."
    return text if len(text) <= budget else ""
