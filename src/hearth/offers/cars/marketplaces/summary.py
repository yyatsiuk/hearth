"""Group compact search receipts while retaining the individual reads in JSON."""

from collections import Counter

from hearth.offers.cars.contracts import Coverage, Report
from hearth.offers.cars.marketplaces.coverage import InventoryCoverage
from hearth.offers.cars.render_text import _source

# A default listings query can also select an auction URL without naming a market.
_RETAIL = {
    "autotempest",
    "autotrader",
    "truecar",
    "autolist",
    "cars_com",
    "cargurus",
    "iseecars",
    "carsforsale",
    "carmax",
    "lithia",
    "carvana",
    "autonation",
    "craigslist",
}


def retail_receipts(report: Report) -> bool:
    return all(c.source in _RETAIL for c in report.coverage)


_REFUSED = {"refused", "paywall"}
_FAILED = {"error", "not_found", "unsupported"}


def refused_names(report: Report) -> str:
    return ", ".join(
        dict.fromkeys(_source(c.source) for c in report.coverage if c.status in _REFUSED)
    )


def _why(c: Coverage) -> str:
    reason = c.reason.casefold()
    for match, label in (
        ("deadline", "read timed out"),
        ("error page", "publisher error"),
        ("application error", "publisher error"),
        ("redirect", "unsupported redirect"),
        ("browser closed", "browser closed"),
        ("policy", "policy denied"),
        ("resolve", "DNS failure"),
        ("budget", "read budget reached"),
        ("does not list this model", "model not listed"),
    ):
        if match in reason:
            return label
    if isinstance(c, InventoryCoverage) and c.cards_read:
        return "no matching offers"
    if c.source_total == 0:
        return "zero results"
    return {
        "error": "read failed",
        "not_found": "page unavailable",
        "unsupported": "unsupported page",
        "skipped": "read skipped",
    }.get(c.status, "no usable cards")


def _when(c: Coverage) -> str:
    # A refusal remembered from an earlier call says when, since no request was sent now.
    if c.reason.startswith("Refused ") and c.reason.endswith("not asked again."):
        return " " + c.reason.removeprefix("Refused ").removesuffix(".")
    # A publisher held for a day after three refusals in a row (offer_refusal_horizon.py).
    if c.reason.startswith("Refuses automated reads; not asked until "):
        return " r" + c.reason.removeprefix("R").removesuffix(".")
    return ""


def source_lines(report: Report, base_pages: str | None = None) -> list[str]:
    """Group reads by source; base_pages names a variant label's base-model retries."""
    by_source: dict[str, list[Coverage]] = {}
    for read in report.coverage:
        by_source.setdefault(read.source, []).append(read)
    row_counts = Counter(src for r in report.rows for src in {ref.source for ref in r.refs})
    cars: list[str] = []
    empty: list[str] = []
    refusals: list[str] = []
    for key in dict.fromkeys((*by_source, *row_counts)):
        reads = by_source.get(key, [])
        name = _source(key)
        counts = [c for c in reads if isinstance(c, InventoryCoverage)]
        checked = sum(c.in_bounds for c in counts)
        searched = sum(c.search_from_zip for c in counts)
        deliveries = sum(c.delivery_to_zip + c.delivery_zip_unconfirmed for c in counts)
        total = (
            sum(c.unchecked for c in counts) + checked + deliveries + searched
            if counts
            else row_counts[key]
        )
        if total:
            notes = [f"{checked} in bounds"] if counts and total != checked else []
            if searched:
                notes.append(f"{searched} search origin only")
            if deliveries:
                notes.append(f"{deliveries} delivery")
            # Name the base-model pages only when this source's cars came from them.
            if base_pages and any(
                c.reason.startswith(base_pages)
                and (
                    c.in_bounds
                    + c.unchecked
                    + c.delivery_to_zip
                    + c.delivery_zip_unconfirmed
                    + c.search_from_zip
                )
                for c in counts
            ):
                notes.append(base_pages)
            cars.append(f"{name} {total}" + (f" ({'; '.join(notes)})" if notes else ""))
        refused = [c for c in reads if c.status in _REFUSED]
        if refused:
            refusals.extend(f"{name}{_when(c)} <{c.url}>" for c in refused)
        elif not total and reads:
            last = next((c for c in reversed(reads) if c.status != "skipped"), reads[-1])
            address = f" <{last.url}>" if last.status in _FAILED else ""
            empty.append(f"{name} ({_why(last)}){address}")
    groups = (("Cars", cars), ("None", empty), ("Refused", refusals))
    return [f"{label} · {', '.join(items)}" for label, items in groups if items]
