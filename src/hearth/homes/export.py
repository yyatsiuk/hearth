"""The `--json` reply for homes: the shown homes with every offer, each source listed once.

Wave 1 dumped the report model, where every claim repeats its full source reference:
617,861 characters for 46 homes on the saved Example District pages (13,400 a home). Every claim of
one offer comes from the same page, so the page is listed once under a short key and each
offer carries that key, its locator and its claims as plain fields. Units are implied by the
field names (`*_usd` is USD, `days_on_site` is days), so nothing is lost.
"""

from collections.abc import Iterable
from typing import Any

from hearth.cars.contracts import Coverage, Ref, Row, _exact_json
from hearth.homes.buildings import shown
from hearth.homes.contracts import Home, HomeQuery, HomeReport

UNITS = {"*_usd": "USD", "days_on_site": "days"}


class Sources:
    def __init__(self) -> None:
        self.keys: dict[tuple[str, str, str], str] = {}
        self.listed: dict[str, dict[str, str]] = {}

    def key(self, ref: Ref) -> str:
        found = (ref.source, ref.url, ref.read_at.isoformat())
        if found not in self.keys:
            name = f"s{len(self.keys) + 1}"
            self.keys[found] = name
            self.listed[name] = {"site": ref.source, "url": ref.url, "read_at": found[2]}
        return self.keys[found]


def _offer(row: Row, sources: Sources) -> dict[str, Any]:
    refs = {ref for claim in row.claims for ref in claim.refs} | set(row.refs)
    if len(refs) != 1:
        raise ValueError("a housing offer's claims come from one page")
    (ref,) = refs
    fields: dict[str, Any] = {"src": sources.key(ref), "id": row.key, "locator": ref.locator}
    features = []
    for claim in row.claims:
        if claim.field == "feature":
            features.append(claim.value)
        else:
            fields[claim.field] = claim.value
    if features:
        fields["features"] = features
    return fields


def home_data(home: Home, sources: Sources, parent: str | None) -> dict[str, Any]:
    found: dict[str, Any] = {"key": home.key, "status": home.status}
    if home.unknown:
        found["not_checked"] = list(home.unknown)
    if home.misses:
        found["outside"] = list(home.misses)
    if parent:
        found["in_building"] = parent
    found["offers"] = [_offer(row, sources) for row in home.offers]
    return found


def _coverage(items: Iterable[Coverage]) -> list[dict[str, Any]]:
    return [
        {
            key: value
            for key, value in {
                "site": item.source,
                "url": item.url,
                "status": item.status,
                "reason": item.reason,
                "total": item.source_total,
                "read_at": item.read_at.isoformat() if item.read_at else None,
            }.items()
            if value is not None
        }
        for item in items
    ]


def report_data(q: HomeQuery, report: HomeReport) -> dict[str, Any]:
    """The homes the text reply shows (the limit and the asked bounds apply the same way),
    each with every offer and claim, and the counts of all homes read."""
    sources = Sources()
    homes = [
        home_data(home, sources, parent)
        for building, units in shown(report.homes, q.limit)
        for home, parent in ((building, None), *((unit, building.key) for unit in units))
    ]
    counts = {
        "listings": report.listings,
        "homes": len(report.homes),
        "in_bounds": sum(h.status == "in" for h in report.homes),
        "not_checked": sum(h.status == "unchecked" for h in report.homes),
        "outside": sum(h.status == "out" for h in report.homes),
        "offers": sum(len(h.offers) for h in report.homes),
        "shown": len(homes),
    }
    data: dict[str, Any] = {
        "kind": q.kind,
        "state": q.state,
        "place": q.place.label,
        "counts": counts,
        "units": UNITS,
        "sources": sources.listed,
        "coverage": _coverage(report.coverage),
        "homes": homes,
    }
    if report.window:
        data["sold_window"] = list(report.window)
    return data


def report_json(q: HomeQuery, report: HomeReport) -> str:
    return _exact_json(report_data(q, report))
