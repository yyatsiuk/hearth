"""The `--json` reply for homes: the shown homes with every offer, each source listed once.

Wave 1 dumped the report model, where every claim repeats its full source reference:
617,861 characters for 46 homes on one saved neighbourhood's pages (13,400 a home). Every claim
of one offer comes from the same page, so the page is listed once under a short key and each
offer carries that key, its id and its claims as plain fields; the locator is given only
when it is not the site name and id, and fields every offer of a home states alike (street,
unit, city, state, ZIP, building) are said once for the home. Units are implied by the field
names (`*_usd` is USD, `days_on_site` is days), so nothing is lost.
"""

from collections.abc import Iterable
from typing import Any

from hearth.offers.cars.contracts import Coverage, Ref, Row, _exact_json
from hearth.offers.homes.buildings import shown
from hearth.offers.homes.contracts import Home, HomeQuery, HomeReport

UNITS = {"*_usd": "USD", "days_on_site": "days"}
_PLACE_FIELDS = ("address", "unit", "city", "state", "zip", "building")
_SITE_NAMES = {
    "zillow": "Zillow",
    "redfin": "Redfin",
    "trulia": "Trulia",
    "hotpads": "HotPads",
    "zumper": "Zumper",
    "rentcom": "Rent.",
    "mlslistings": "MLSListings",
}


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
    fields: dict[str, Any] = {"src": sources.key(ref), "id": row.key}
    if ref.locator != _locator(row.key):
        fields["locator"] = ref.locator
    features = []
    for claim in row.claims:
        if claim.field == "feature":
            features.append(claim.value)
        else:
            fields[claim.field] = claim.value
    if features:
        fields["features"] = features
    return fields


def _locator(key: str) -> str:
    """The locator a parser writes for a row key: "zillow/123" was read as "Zillow 123"."""
    site, _, ident = key.partition("/")
    return f"{_SITE_NAMES.get(site, site)} {ident}"


def home_data(home: Home, sources: Sources, parent: str | None) -> dict[str, Any]:
    found: dict[str, Any] = {"key": home.key, "status": home.status}
    if home.unknown:
        found["not_checked"] = list(home.unknown)
    if home.misses:
        found["outside"] = list(home.misses)
    if parent:
        found["in_building"] = parent
    offers = [_offer(row, sources) for row in home.offers]
    # Fields every offer states alike are said once for the home (the join agreed on them).
    shared = {
        name: offers[0][name]
        for name in _PLACE_FIELDS
        if name in offers[0] and all(o.get(name) == offers[0][name] for o in offers)
    }
    found.update(shared)
    found["offers"] = [{k: v for k, v in o.items() if k not in shared} for o in offers]
    return found


def _coverage(items: Iterable[Coverage], sources: Sources) -> list[dict[str, Any]]:
    """Each site's outcome; a page already listed under sources is named by its key."""
    listed = {(v["site"], v["url"]): k for k, v in sources.listed.items()}
    return [
        {
            key: value
            for key, value in {
                "site": item.source,
                "src": listed.get((item.source, item.url)),
                "url": None if (item.source, item.url) in listed else item.url,
                "status": item.status,
                "reason": item.reason,
                "total": item.source_total,
                "read_at": None
                if (item.source, item.url) in listed or item.read_at is None
                else item.read_at.isoformat(),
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
        "coverage": _coverage(report.coverage, sources),
        "homes": homes,
    }
    if report.window:
        data["sold_window"] = list(report.window)
    return data


def report_json(q: HomeQuery, report: HomeReport) -> str:
    return _exact_json(report_data(q, report))
