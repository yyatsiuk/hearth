"""MLSListings recently sold pages: plain cards with the sale date, price, beds, baths, size.

Read live on 2026-11-26 as a second source of dated sales when Zillow, Redfin and Trulia all
turned the reader away. It is the San Francisco Bay Area MLS's public site, so other regions
have no rows here. Cards name the listing agent and phone; those lines are never read.
"""

import re
from datetime import date, datetime
from decimal import Decimal

from hearth.engine.snapshot.model import PageSnapshot
from hearth.models import Document
from hearth.offers.cars.contracts import ReadTarget, Row
from hearth.offers.homes.contracts import HomeQuery
from hearth.offers.homes.normalize import money
from hearth.offers.homes.pages import Page, bath_range, bed_range, cards, ref, size_range
from hearth.offers.homes.rows import Listing, listing_row

_SOLD = re.compile(r"Sold on ([A-Z][a-z]{2}) (\d{1,2}), (\d{4})")
_FACTS = re.compile(
    r"\*\*(\d+)\*\*Bd\*\*(\d+(?:\.\d+)?)\*\*Ba(?:\*\*([\d,]+)\*\*Sq Ft(?! Lot))?", re.IGNORECASE
)
_ADDRESS = re.compile(
    r"^(?P<street>[^,]+),\s*(?P<city>[^,]+),\s*(?P<state>[A-Z]{2})\s+(?P<zip>\d{5})$"
)
_TOTAL = re.compile(r"Recently Sold Real Estate \\?& Homes: ([\d,]+) Results")
_TYPES = ("Single Family Residence", "Condominium", "Townhouse", "Multi-Family", "Duplex")


def _sold_on(body: str) -> date | None:
    if not (match := _SOLD.search(body)):
        return None
    try:
        return datetime.strptime(f"{match[1]} {match[2]} {match[3]}", "%b %d %Y").date()
    except ValueError:
        return None


def _listing(url: str, title: str, body: str) -> Listing | None:
    place = _ADDRESS.match(" ".join(title.split()))
    price_line = next((line for line in body.splitlines() if "Sold on" in line), "")
    amount = money(price_line)
    if (
        place is None
        or amount is None
        or not url.startswith("https://www.mlslistings.com/property/")
    ):
        return None
    facts = _FACTS.search(body)
    kind = next((t for t in _TYPES if t in body), None)
    return Listing(
        source="mlslistings",
        listing_id=url.rstrip("/").rsplit("/", 1)[-1],
        url=url,
        street=place["street"],
        price_field="sold_usd",
        price=Decimal(amount),
        basis="unit",
        city=place["city"],
        state=place["state"],
        zip=place["zip"],
        beds=bed_range(facts[1], facts[1]) if facts else None,
        baths=bath_range(facts[2], facts[2]) if facts else None,
        sqft=size_range(facts[3], facts[3]) if facts and facts[3] else None,
        sold_on=_sold_on(body),
        home_type=kind.lower() if kind else None,
    )


def parse(q: HomeQuery, target: ReadTarget, doc: Document, snapshot: PageSnapshot) -> Page:
    if not q.sold:
        return Page(())
    rows: list[Row] = []
    for url, (title, body) in cards(doc.markdown).items():
        listing = _listing(url, title, body)
        if (
            listing
            and listing.sold_on
            and (row := listing_row(listing, ref(target, doc, f"MLSListings {listing.listing_id}")))
        ):
            rows.append(row)
    total = int(match[1].replace(",", "")) if (match := _TOTAL.search(doc.markdown)) else None
    return Page(tuple(rows), total)
