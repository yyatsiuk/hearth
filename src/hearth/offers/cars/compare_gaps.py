"""Name each compare address that gave no car, by its address, and why.

One unreadable address used to fail the whole compare with "urls[2] must be a supported
public car source page" (buyer run, 2026-11-26). A compare now reads the others and says
which address was left out; a caller can always give that car's VIN instead.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from urllib.parse import urlsplit

from hearth.models import Frozen
from hearth.offers.cars.analysis.evidence import claims, norm
from hearth.offers.cars.analysis.presentation import render_market
from hearth.offers.cars.analysis.subjects import Selector, origin
from hearth.offers.cars.contracts import CarQuery, Coverage, Report, Row, _PublicURL, _Text
from hearth.offers.cars.geo import nearest_zip
from hearth.offers.cars.render_text import _source

UNREADABLE = "hearth cannot read this address"
_READ = frozenset({"ok", "partial"})
_REASONS = {
    "refused": "the publisher refused the read",
    "paywall": "the page is behind a paywall",
    "not_found": "the listing is gone",
    "empty": "the page showed no active car",
    "error": "the read failed",
    "unsupported": "the page had no readable content",
    "skipped": "the read was not made within the call's budget",
}
_ADVICE = "Give the car's VIN instead."


class LeftOut(Frozen):
    url: _PublicURL
    reason: _Text


class CompareReport(Report):
    left_out: tuple[LeftOut, ...] = ()
    requested: int = 0
    # Where the comparables were searched when the caller gave no place, and from which
    # publisher's listing; or that no listing stated one.
    place: str | None = None
    place_from: str | None = None
    place_needed: bool = False


@dataclass(frozen=True, slots=True)
class ComparePlace:
    scope: CarQuery
    place: str | None = None
    source: str | None = None


def _stated(q: CarQuery, row: Row) -> tuple[str, str] | None:
    if zip_code := origin(q, row):
        return zip_code, f"ZIP {zip_code}"
    cities = [c.value for c in claims(row, "location") if isinstance(c.value, str)]
    if len({norm(city) for city in cities}) != 1 or not (zip_code := nearest_zip(cities[0])):
        return None
    return zip_code, f"{cities[0]} (ZIP {zip_code})"


def compare_place(q: CarQuery, rows: tuple[Row | None, ...]) -> ComparePlace:
    """Without a caller place, the first readable listing that states one sets it, as a
    check turns its listing's city into a ZIP; comparables are then searched around it."""
    if q.zip:
        return ComparePlace(q)
    for row in rows:
        if row is not None and row.refs and (found := _stated(q, row)):
            zip_code, place = found
            return ComparePlace(q.model_copy(update={"zip": zip_code}), place, row.refs[0].source)
    return ComparePlace(q)


def _page(url: str) -> tuple[str, str]:
    # Provider coverage names the normalized address: www host, no query, no trailing slash.
    parts = urlsplit(url)
    return (parts.hostname or "").removeprefix("www."), parts.path.rstrip("/")


def _reason(page: str, coverage: Iterable[Coverage], *, remembered: bool) -> str:
    statuses = [c.status for c in coverage if _page(c.url) == _page(page)]
    if any(status in _READ for status in statuses):
        if remembered:
            return "the search page that listed it no longer shows it"
        return "the page did not identify one car"
    found = next((status for status in statuses if status in _REASONS), None)
    return _REASONS[found] if found else "the page was not read"


def left_out(
    urls: tuple[str, ...],
    selectors: tuple[Selector, ...],
    resolved: tuple[Row | None, ...],
    coverage: tuple[Coverage, ...],
    unreadable: tuple[str, ...],
) -> tuple[LeftOut, ...]:
    """Each requested address without a resolved car, in request order."""
    missing = dict.fromkeys(unreadable, UNREADABLE)
    for selector, row in zip(selectors, resolved, strict=True):
        if row is None and (target := selector.target) is not None:
            page = selector.card_from or target.url
            missing[target.url] = _reason(page, coverage, remembered=bool(selector.card_from))
    return tuple(LeftOut(url=url, reason=missing[url]) for url in urls if url in missing)


def gap_lines(report: CompareReport) -> tuple[str, ...]:
    cars = len(report.rows)
    plain = (
        (f"A comparison needs at least two readable cars; these addresses gave {cars}.",)
        if cars < 2 and report.requested
        else ()
    )
    where: tuple[str, ...] = ()
    if report.place and report.place_from:
        listing = _source(report.place_from)
        where = (
            f"Comparables searched around {report.place}, the place on the {listing} listing.",
        )
    elif report.place_needed:
        where = ("No listing states a place; give a destination for a price position.",)
    return (
        *plain,
        *(f"Left out <{gap.url}> · {gap.reason}. {_ADVICE}" for gap in report.left_out),
        *where,
    )


def render_compare(report: Report, q: CarQuery, *, max_chars: int) -> str:
    """The comparison table, with the left-out addresses right under its header line."""
    lines = gap_lines(report) if isinstance(report, CompareReport) else ()
    if not lines:
        return render_market(report, q, max_chars=max_chars)
    notes = "\n".join(lines)
    table = render_market(report, q, max_chars=max(0, max_chars - len(notes) - 1))
    header, _, rest = table.partition("\n")
    return "\n".join(part for part in (header, notes, rest) if part)
