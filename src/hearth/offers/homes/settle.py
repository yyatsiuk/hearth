"""Settle an asked feature on a listing's own page when its search card did not state it.

On 2026-11-26 an agent asked for the cheapest Capitol Hill 1-bedroom with in-unit laundry and
got "0 in bounds · 58 could not be checked": no card it read named laundry. The cheapest few
homes that miss only the feature check get their listing page read, one page per site, inside
the call's read cap; the page says the home has it, does not, or does not say.
"""

import logging
from collections import Counter
from urllib.parse import urlsplit

from hearth.engine.snapshot.model import PageSnapshot
from hearth.models import Document
from hearth.offers.cars.contracts import ReadTarget, Row
from hearth.offers.cars.source_reads import wall_status
from hearth.offers.homes.analysis import text
from hearth.offers.homes.contracts import Home, HomeQuery
from hearth.offers.homes.detail import facts, page_row, settle
from hearth.offers.homes.pages import price_field

log = logging.getLogger(__name__)
PAGES = 3
# Sites whose listing pages were read live, first; HotPads answered HTTP 403 (2026-11-26).
_PREFERRED = ("zumper", "rentcom", "redfin", "trulia", "zillow", "hotpads")
_HOSTS = {
    "zumper": "www.zumper.com",
    "rentcom": "www.rent.com",
    "redfin": "www.redfin.com",
    "trulia": "www.trulia.com",
    "zillow": "www.zillow.com",
    "hotpads": "hotpads.com",
}


def _page_of(home: Home, refused: set[str]) -> Row | None:
    rows = [
        row
        for row in home.offers
        if (site := row.refs[0].source) in _HOSTS
        and site not in refused
        and urlsplit(text(row, "listing_url") or "").hostname == _HOSTS[site]
    ]
    return min(rows, key=lambda row: _PREFERRED.index(row.refs[0].source), default=None)


def candidates(
    q: HomeQuery, homes: tuple[Home, ...], refused: set[str], room: int
) -> list[tuple[Row, ReadTarget]]:
    """The cheapest homes that miss only the feature check, one listing page per site."""
    picked: list[tuple[Row, ReadTarget]] = []
    sites: set[str] = set()
    for home in homes:
        if len(picked) >= min(PAGES, room):
            break
        if home.status != "unchecked" or home.unknown != ("features",):
            continue
        row = _page_of(home, refused | sites)
        url = text(row, "listing_url") if row else None
        if row is None or url is None:
            continue
        sites.add(row.refs[0].source)
        target = ReadTarget(source=row.refs[0].source, url=url, role="detail")
        picked.append((row, target))
    return picked


def page_offer(
    q: HomeQuery, target: ReadTarget, doc: Document, snapshot: PageSnapshot | None, base: Row
) -> tuple[Row | None, dict[str, str]]:
    """The page's facts as one more offer of the home, and each asked feature's answer."""
    if wall_status(doc) or not doc.ok or snapshot is None or not doc.markdown.strip():
        return None, {"page": "page refused or empty"}
    try:
        found = facts(target.source, doc, snapshot)
    except (AttributeError, TypeError, ValueError, KeyError) as exc:
        log.warning("Housing listing page %s did not parse (%s)", target.source, type(exc).__name__)
        return None, {"page": "page refused or empty"}
    answers: dict[str, str] = {wanted: settle(wanted, found.labels) for wanted in q.features}
    row = page_row(target, doc, found, base, price_field(q))
    if row is None:
        return None, {}
    checks = tuple(
        row.claims[0].model_copy(update={"field": "page_says", "value": f"{w}: {a}"})
        for w, a in answers.items()
    )
    return row.model_copy(update={"claims": (*row.claims, *checks)}), answers


def tally(answers: list[dict[str, str]]) -> tuple[tuple[str, int], ...]:
    counts: Counter[str] = Counter()
    for found in answers:
        if found:
            counts[_overall(found)] += 1
    return tuple(sorted(counts.items()))


def _overall(found: dict[str, str]) -> str:
    if "page" in found:
        return found["page"]
    if all(answer == "has it" for answer in found.values()):
        return "has it"
    return "does not" if "does not" in found.values() else "not stated"
