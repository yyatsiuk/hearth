"""`home_check`: one home's asked rent or price against comparable listings in its place.

The home comes from the caller's attributes, or from its listing page when the site lets the
reader in; a refused page is said by name and the check goes on from the attributes given.
The comparables are a fresh search of the same place and bedrooms (`research_homes`).
"""

import logging
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal
from urllib.parse import urlsplit

from hearth.offers.cars.contracts import ReadTarget, Row
from hearth.offers.cars.read_limits import limit_note
from hearth.offers.cars.source_reads import wall_status
from hearth.offers.homes.analysis import listing_key
from hearth.offers.homes.check import Standing, Subject, standing
from hearth.offers.homes.contracts import HomeQuery, HomeReport, Place
from hearth.offers.homes.detail import Facts, facts, page_row
from hearth.offers.homes.service import ReadPage, research_homes

log = logging.getLogger(__name__)
SITES = {
    "www.redfin.com": "redfin",
    "www.zillow.com": "zillow",
    "www.trulia.com": "trulia",
    "hotpads.com": "hotpads",
    "www.zumper.com": "zumper",
    "www.rent.com": "rentcom",
}


class CheckError(ValueError):
    """Fixed text naming what the check needs."""


@dataclass(frozen=True)
class CheckAsk:
    topic: Literal["rent", "sale"]
    place: Place | None
    radius_mi: int | None
    beds: int | None
    baths: Decimal | None
    sqft: int | None
    price: Decimal | None
    url: str | None
    limit: int = 5


@dataclass(frozen=True)
class CheckReport:
    ask: CheckAsk
    subject: Subject
    place: Place
    standing: Standing
    search: HomeReport
    listing: Row | None = None
    listing_note: str | None = None


async def _listing(ask: CheckAsk, read: ReadPage) -> tuple[Facts | None, Row | None, str | None]:
    if ask.url is None:
        return None, None, None
    source = SITES.get(urlsplit(ask.url).hostname or "")
    if source is None:
        raise CheckError(
            "urls[1] must be a listing on Redfin, Zillow, Trulia, HotPads, Zumper or Rent."
        )
    target = ReadTarget(source=source, url=ask.url, role="detail")
    doc, snapshot = await read(target)
    code = f" (HTTP {doc.http_status})" if doc.http_status else ""
    if note := limit_note(doc):
        said = "is rate limiting reads; read it again later" if note.action else "could not be read"
        return None, None, f"the listing page {said}{code}"
    if wall := wall_status(doc):
        return (
            None,
            None,
            f"the listing page {wall}{code}"
            if wall == "paywall"
            else f"the listing page was refused{code}",
        )
    if not doc.ok or snapshot is None or not doc.markdown.strip():
        return None, None, f"the listing page could not be read{code}"
    try:
        found = facts(source, doc, snapshot)
    except (AttributeError, TypeError, ValueError, KeyError) as exc:
        log.warning("Housing listing page %s did not parse (%s)", source, type(exc).__name__)
        return None, None, "the listing page's data did not parse"
    field = "rent_usd" if ask.topic == "rent" else "ask_usd"
    return found, page_row(target, doc, found, None, field), None


def _subject(ask: CheckAsk, found: Facts | None, row: Row | None) -> tuple[Subject, Place]:
    place = ask.place or (Place(zip=found.zip) if found and found.zip else None)
    if place is None:
        raise CheckError("home_check needs destination, or a listing page that states its ZIP.")
    beds = ask.beds if ask.beds is not None else (found.beds[0] if found and found.beds else None)
    if beds is None:
        raise CheckError("home_check needs beds; the listing page did not state them.")
    return (
        Subject(
            beds=beds,
            price=ask.price or (found.price if found else None),
            baths=ask.baths or (found.baths[0] if found and found.baths else None),
            sqft=ask.sqft or (found.sqft[0] if found and found.sqft else None),
            key=f"home/{listing_key(row)}" if row else None,
        ),
        place,
    )


async def research_check(ask: CheckAsk, read: ReadPage) -> CheckReport:
    found, row, note = await _listing(ask, read)
    subject, place = _subject(ask, found, row)
    q = HomeQuery(
        kind=ask.topic,
        place=place,
        radius_mi=ask.radius_mi,
        beds=(subject.beds, subject.beds),
        limit=20,
    )
    search = await research_homes(q, read)
    return CheckReport(
        ask=ask,
        subject=subject,
        place=place,
        standing=standing(subject, search.homes),
        search=search,
        listing=row,
        listing_note=note,
    )
