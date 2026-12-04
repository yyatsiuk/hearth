"""Order and bound the combined public report for one vehicle."""

from decimal import Decimal
from hashlib import blake2s
from itertools import chain

from hearth.offers.cars.contracts import Claim, Report, Row
from hearth.offers.cars.history.display import GAPS, MENUS, HistoryReport, _name
from hearth.offers.cars.history.menus import _NMVTIS
from hearth.offers.cars.history.summary import identity
from hearth.offers.cars.history.timeline import spotlight
from hearth.offers.cars.history.values import _PACIFIC
from hearth.offers.cars.history.web_display import _event, _listing_badges, _reports
from hearth.offers.cars.render_text import _text, _value
from hearth.output.reply_text import _delimiters

_MAX_CHARS = 2500
_HISTORY = {
    "odometer": "Odometer",
    "listing": "Listing reports",
    "auction": "Auction",
    "recalls": "Recalls",
    "complaints": "Complaints",
    "investigations": "Investigations",
    "crash": "Crash rating",
}
_FLAG_WORDS = (("title",), ("accident",), ("auction",), ("mileage", "odometer"), ("recall",))


def _claims(report: Report | None, field: str, *, subject: bool = False) -> tuple[Claim, ...]:
    rows = (report.rows[:1] if subject else report.rows) if report else ()
    return tuple(c for row in rows for c in row.claims if c.field == field)


def _line(label: str, *claims: Claim) -> str:
    values = " · ".join(dict.fromkeys(map(_value, claims)))
    ref = claims[0].refs[0]
    stamp = ref.read_at.astimezone(_PACIFIC).date()
    return f"{label} · {values} [{_name(ref.source)} {stamp}](<{ref.url}>)"


def _has_identity(row: Row) -> bool:
    fields = {claim.field for claim in row.claims}
    return {"year", "make", "model"} <= fields


def _identity(history: Report | None, facts: Report | None, price: Report | None) -> str:
    named = _claims(history, "identity")
    if not named:
        rows = chain.from_iterable(r.rows for r in (facts, price) if r)
        if row := next((r for r in rows if _has_identity(r)), None):
            named = (identity(row),)
    return _line("Identity", named[0]) if named else "Identity unavailable from public sources."


def _price(report: Report | None) -> str:
    if report is None:
        return ""
    position = _claims(report, "market_position", subject=True)
    amount = next(
        (
            claim
            for field in ("subject_ask_usd", "ask_usd", "sold_price_usd", "current_bid_usd")
            for claim in _claims(report, field, subject=True)
        ),
        None,
    )
    expected = _claims(report, "market_expected_usd", subject=True) or _claims(
        report, "sample_median_usd", subject=True
    )
    sample = _claims(report, "unique_vehicles", subject=True)
    pieces = []
    if position:
        pieces.append(_line("Price position", position[0], *((amount,) if amount else ())))
    elif amount:
        pieces.append(_line("Observed price", amount))
    if report.message:
        pieces.append(_text(report.message))
    if expected:
        pieces.append(
            f"expected {_value(expected[0])}" if position else _line("Expected ask", expected[0])
        )
    difference = _claims(report, "difference_usd", subject=True)
    pct = _claims(report, "difference_pct", subject=True)
    if difference and pct:
        delta, rate = difference[0], pct[0]
        if isinstance(delta.value, (int, Decimal)) and isinstance(rate.value, (int, Decimal)):
            direction = "below" if delta.value < 0 else "above"
            cash = _value(delta.model_copy(update={"value": abs(delta.value)}))
            relative = _value(rate.model_copy(update={"value": abs(rate.value)}))
            pieces.append(
                f"{cash} {direction} expected, {relative}" if delta.value else "at expected"
            )
    where = _claims(report, "sample_area", subject=True)[:1]  # "within 200 mi of ZIP 98101"
    if sample and (
        expected or (position and not str(position[0].value).startswith("Not enough comparables"))
    ):
        named = _claims(report, "model", subject=True)[:1]  # "5 CR-V Hybrid comparables"
        counted = (_value(sample[0]), *map(_value, named), "comparables", *map(_value, where))
        pieces.append(" ".join(counted))
    scope = _claims(report, "sample_scope", subject=True)
    if scope and "no local radius verified" in str(scope[0].value) and not where:
        pieces.append("U.S. sample, local radius unverified")
    return " · ".join(pieces)


def _flags(history: Report | None, price: Report | None) -> tuple[str, ...]:
    flags: dict[str, str] = {}
    for report in (history, price):
        for field, label in (
            ("red_flag", "Flag"),
            ("title_label", "Title wording"),
            ("accident_label", "Accident wording"),
            ("reported_open_recalls", "Listing-reported open recalls"),
            ("recall_label", "Listing recall badge"),
        ):
            for claim in _claims(report, field, subject=report is price):
                flags.setdefault(str(claim.value).casefold(), _line(label, claim))

    def rank(item: tuple[str, str]) -> int:
        words = " ".join(item).casefold()
        return next(
            (i for i, keys in enumerate(_FLAG_WORDS) if any(key in words for key in keys)),
            len(_FLAG_WORDS),
        )

    return tuple(line for _, line in sorted(flags.items(), key=rank))


def _paid() -> str:
    menus = " · ".join(
        f"[{c.value}](<{c.refs[0].url}>) ({c.refs[0].read_at.astimezone(_PACIFIC).date()})"
        for c in MENUS
    )
    return f"Paid reports · {menus} per report · [DOJ NMVTIS providers](<{_NMVTIS}>)."


def _fit(sections: tuple[str, ...], footer: tuple[str, ...]) -> str:
    # Keep the paid/public limits and deadline status. Add only complete, attributed lines.
    header = "Car check"
    body_limit = _MAX_CHARS - 180
    reserved = len("\n".join(footer)) + 40
    lines: list[str] = []
    used = 0
    for section in sections:
        if section and used + len(section) + 1 <= body_limit - reserved:
            lines.append(section)
            used += len(section) + 1
    if len(lines) < sum(bool(section) for section in sections):
        lines.append("More detail available by topic.")
    body = "\n".join((*lines, *footer))
    opening, closing = _delimiters(
        "car source observations", blake2s(body.encode(), digest_size=8).hexdigest()
    )
    return "\n".join((header, opening, body, closing))


def render_check(reports: dict[str, Report], notices: tuple[str, ...]) -> str:
    history, facts, price = (reports.get(name) for name in ("History", "Facts", "Price"))
    vehicle_history = not isinstance(history, HistoryReport) or bool(history.unchecked)
    history_lines = tuple(
        _line(label, c) for field, label in _HISTORY.items() for c in _claims(history, field)
    )
    if fuel := _claims(history, "fuel"):
        history_lines += (_line("Fuel economy (city/hwy/combined)", *fuel),)
    if vehicle_history and history is not None and not history_lines:
        history_lines = ("History unavailable from public sources.",)
    web = history if isinstance(history, HistoryReport) and history.web else None
    web_flags, web_lines, exact = _web_sections(web)
    access = tuple(
        dict.fromkeys(
            f"{_name(item.source)} {item.status}"
            for report in reports.values()
            for item in report.coverage
            if item.status in {"refused", "paywall"}
        )
    )
    footer = (
        *notices,
        *exact,
        *(("Source access · " + " · ".join(access[:4]) + ".",) if access else ()),
        *(
            ("Auction past unverified.",)
            if vehicle_history and history and not web and not _claims(history, "auction")
            else ()
        ),
        *(
            ("Listing history unverified.",)
            if vehicle_history and history and not web and not _claims(history, "listing")
            else ()
        ),
        *((_text(GAPS), _paid()) if vehicle_history else ()),
    )
    notes = tuple(map(_text, history.notes)) if isinstance(history, HistoryReport) else ()
    return _fit(
        (
            _identity(history, facts, price),
            _price(price),
            *_flags(history, price),
            *web_flags,
            *web_lines,
            *history_lines,
            *notes,
        ),
        footer,
    )


def _web_sections(
    report: HistoryReport | None,
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    if report is None or report.web is None:
        return (), (), ()
    flags = tuple(
        f"Flag · {_text(note.text)} · [source](<{note.refs[0].url}>)"
        for note in report.timeline_notes
        if note.priority and note.refs
    )
    counts = report.web
    lines = (
        _listing_badges(report.timeline),
        f"VIN web · {counts.verified_pages} verified · "
        f"{counts.pages_read}/{counts.attempts} pages read.",
        *map(_event, spotlight(report.timeline, 1)),
        *_reports(report),
    )
    exact: tuple[str, ...] = ()
    if recall := report.recall:
        if recall.open_count is None:
            exact = (
                f"[Official lookup for this VIN](<{recall.ref.url}>) · repair status unknown.",
            )
        else:
            line = f"{recall.open_count} open recalls for this VIN · [NHTSA](<{recall.ref.url}>)"
            if recall.open_count:
                flags += (f"Flag · {line}",)
            else:
                exact = (line,)
    return flags, lines, exact
