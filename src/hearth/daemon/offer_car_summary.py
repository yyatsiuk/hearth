"""Order and bound the combined public report for one vehicle."""

from hashlib import blake2s
from itertools import chain

from hearth.cars.contracts import Claim, Report, Row
from hearth.cars.history.display import _PACIFIC, GAPS, MENUS, HistoryReport, _name
from hearth.cars.history.menus import _NMVTIS
from hearth.cars.history.summary import identity
from hearth.cars.history.timeline import spotlight
from hearth.cars.history.web_display import _event, _listing_badges, _reports
from hearth.cars.render_text import _text, _value
from hearth.document_output import _delimiters

_MAX_CHARS = 2500
_HISTORY = {
    "odometer": "Odometer",
    "listing": "Listing reports",
    "auction": "Auction",
    "recalls": "Recalls",
    "complaints": "Complaints",
    "investigations": "Investigations",
    "crash": "Crash rating",
    "fuel": "Fuel economy",
}
_FLAG_WORDS = (("title",), ("accident",), ("auction",), ("mileage", "odometer"), ("recall",))


def _claims(report: Report | None, field: str) -> tuple[Claim, ...]:
    return tuple(c for row in report.rows for c in row.claims if c.field == field) if report else ()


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
    position = _claims(report, "market_position")
    amount = next(
        (
            claim
            for field in ("subject_ask_usd", "ask_usd", "sold_price_usd", "current_bid_usd")
            for claim in _claims(report, field)
        ),
        None,
    )
    if not position:
        if report and report.message:
            return _text(report.message)
        return _line("Observed price", amount) if amount else ""
    sample = _claims(report, "unique_vehicles")
    verdict = _line("Price position", position[0], *((amount,) if amount else ()))
    if sample and not str(position[0].value).startswith("Not enough comparables"):
        verdict += f" · {_value(sample[0])} comparables"
    if expected := _claims(report, "market_expected_usd"):
        verdict += f" · expected {_value(expected[0])}"
    if accuracy := _claims(report, "market_typical_error_pct"):
        verdict += f" · {_value(accuracy[0])} typical error"
    return verdict


def _flags(history: Report | None, price: Report | None) -> tuple[str, ...]:
    flags: dict[str, str] = {}
    for report in (history, price):
        for field, label in (
            ("red_flag", "Flag"),
            ("title_label", "Title wording"),
            ("accident_label", "Accident wording"),
            ("reported_open_recalls", "Listing-reported open recalls"),
        ):
            for claim in _claims(report, field):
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
    history_lines = tuple(
        _line(label, c) for field, label in _HISTORY.items() for c in _claims(history, field)
    )
    if history is not None and not history_lines:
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
            if history and not web and not _claims(history, "auction")
            else ()
        ),
        *(
            ("Listing history unverified.",)
            if history and not web and not _claims(history, "listing")
            else ()
        ),
        _text(GAPS),
        _paid(),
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
        *map(_event, spotlight(report.timeline, 3)),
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
