"""Each site's search address for a place, beds and price, as the site itself writes it.

Shapes were read live on 2026-11-26: Redfin takes a ZIP only (its city and neighbourhood
pages need the site's own numeric id); Zillow's filtered ZIP pages need the ZIP's city in
the path, and its ZIP-only form (`/homes/recently_sold/<zip>_rb/`) is used without one;
Zumper and Rent. have no ZIP pages, so a ZIP is read through its city's page. Filters a site
was not seen to honour are left to the local bounds check.
"""

import json
from dataclasses import dataclass
from decimal import Decimal
from urllib.parse import quote

from hearth.offers.homes.contracts import HomeQuery, Place
from hearth.offers.homes.places import STATES, dashed

RENT_SOURCES = ("redfin", "trulia", "hotpads", "zillow", "zumper", "rentcom")
SALE_SOURCES = ("redfin", "zillow", "trulia")
SOLD_SOURCES = ("redfin", "zillow", "mlslistings")
# Sites whose ZIP search needs the ZIP's city: read after the others have named it.
NEEDS_CITY = frozenset(("zillow", "zumper", "rentcom"))
Town = tuple[str, str]
_NO_TOWN = "the ZIP's city was not known from the other sites"
NAMES = {
    "redfin": "Redfin",
    "zillow": "Zillow",
    "trulia": "Trulia",
    "hotpads": "HotPads",
    "zumper": "Zumper",
    "rentcom": "Rent.",
    "mlslistings": "MLSListings",
}


@dataclass(frozen=True)
class Address:
    url: str | None
    reason: str = ""


def sources(q: HomeQuery) -> tuple[str, ...]:
    if q.kind == "rent":
        return RENT_SOURCES
    return SOLD_SOURCES if q.sold else SALE_SOURCES


def _k(amount: int) -> str:
    # Redfin writes prices in thousands: 6.5k, 900k. Only decimals lose trailing zeros.
    thousands = f"{Decimal(amount) / 1000:f}"
    if "." in thousands:
        thousands = thousands.rstrip("0").rstrip(".")
    return thousands + "k"


def _redfin(q: HomeQuery, place: Place) -> Address:
    if place.zip is None:
        return Address(None, "its search addresses need a ZIP")
    low, high = q.beds or (None, None)
    floor, ceiling = q.price or (None, None)
    parts = [
        *([f"min-beds={low}"] if low else []),
        *([f"max-beds={high}"] if high is not None else []),
        *([f"min-price={_k(floor)}"] if floor else []),
        *([f"max-price={_k(ceiling)}"] if ceiling else []),
        *(["sort=lo-price"] if q.sort == "price" and not q.sold else []),
        *(["include=sold-6mo"] if q.sold else []),
    ]
    path = f"/zipcode/{place.zip}" + ("/apartments-for-rent" if q.kind == "rent" else "")
    return Address(
        "https://www.redfin.com" + path + ("/filter/" + ",".join(parts) if parts else "")
    )


def _zillow_state(q: HomeQuery) -> str:
    low, high = q.beds or (None, None)
    floor, ceiling = q.price or (None, None)
    state: dict[str, object] = {}
    if q.beds:
        state["beds"] = {"min": low, "max": high}
    if q.price:
        state["mp" if q.kind == "rent" else "price"] = {"min": floor, "max": ceiling}
    if q.kind == "rent":
        state["fr"] = {"value": True}
    if q.sold:
        state["rs"] = {"value": True}
    if q.kind == "rent" or q.sold:
        state.update(
            {key: {"value": False} for key in ("fsba", "fsbo", "nc", "cmsn", "auc", "fore")}
        )
    if q.sort == "price" and not q.sold:
        state["sortSelection"] = {"value": "pricea"}
    body = json.dumps({"filterState": state, "isListVisible": True}, separators=(",", ":"))
    return "?searchQueryState=" + quote(body, safe="")


def _zillow(q: HomeQuery, place: Place, town: Town | None) -> Address:
    state = (place.state or "").lower()
    if place.zip is not None and (q.sold or town is None):
        # Zillow's ZIP-only form needs no city; read live for sold homes on 2026-11-26
        # (newest first). The rent and sale forms are its siblings; filters stay local.
        kind = "recently_sold" if q.sold else ("for_rent" if q.kind == "rent" else "for_sale")
        return Address(f"https://www.zillow.com/homes/{kind}/{place.zip}_rb/")
    if place.zip is not None and town is not None:
        slug = f"{dashed(town[0])}-{town[1].lower()}-{place.zip}"
    else:
        slug = "-".join(dashed(part) for part in (place.hood, place.city, state) if part)
    tail = "rentals/" if q.kind == "rent" else ("sold/" if q.sold else "")
    return Address(f"https://www.zillow.com/{slug}/{tail}{_zillow_state(q)}")


def _trulia(q: HomeQuery, place: Place) -> Address:
    if place.zip is not None:
        where = f"{place.zip}_zip"
    else:
        names = [part.replace(" ", "_") for part in (place.city, place.hood) if part]
        where = ",".join([*names, place.state or ""])
    low = (q.beds or (None, None))[0]
    floor, ceiling = q.price or (None, None)
    parts = [
        *([f"{low}p_beds"] if low else []),
        *([f"{floor or 0}-{ceiling}_price"] if ceiling else []),
        *(["price;a_sort"] if q.sort == "price" else []),
    ]
    kind = "for_rent" if q.kind == "rent" else "for_sale"
    return Address(
        f"https://www.trulia.com/{kind}/{quote(where, safe=',')}/" + "".join(f"{p}/" for p in parts)
    )


def _hotpads(q: HomeQuery, place: Place) -> Address:
    where = place.zip or "-".join(dashed(p) for p in (place.hood, place.city, place.state) if p)
    low = (q.beds or (None, None))[0]
    floor, ceiling = q.price or (None, None)
    params = [
        *([f"beds={low}"] if low is not None else []),
        *([f"price={floor or 0}-{ceiling}"] if ceiling else []),
    ]
    return Address(
        f"https://hotpads.com/{where}/apartments-for-rent"
        + ("?" + "&".join(params) if params else "")
    )


def _one_size(q: HomeQuery) -> int | None:
    low, high = q.beds or (None, None)
    return low if low is not None and low == high else None


def _zumper(q: HomeQuery, place: Place, town: Town | None) -> Address:
    city, state = town or (place.city, place.state)
    if city is None or state is None:
        return Address(None, _NO_TOWN)
    beds = _one_size(q)
    ceiling = (q.price or (None, None))[1]
    parts = [
        f"{dashed(city)}-{state.lower()}",
        *([dashed(place.hood)] if place.hood else []),
        *(["studios" if beds == 0 else f"{beds}-beds"] if beds is not None else []),
        *([f"under-{ceiling}"] if ceiling else []),
    ]
    return Address("https://www.zumper.com/apartments-for-rent/" + "/".join(parts))


def _rentcom(q: HomeQuery, place: Place, town: Town | None) -> Address:
    city, state = town or (place.city, place.state)
    if city is None or state is None or state not in STATES:
        return Address(None, _NO_TOWN)
    beds = _one_size(q)
    ceiling = (q.price or (None, None))[1]
    filters = "_".join(
        [
            *([f"{beds}-bedroom"] if beds else []),
            *([f"max-price-{ceiling}"] if ceiling else []),
        ]
    )
    path = f"/{dashed(STATES[state])}/{dashed(city)}-apartments"
    path += f"/{dashed(place.hood)}-neighborhood" if place.hood else ""
    return Address("https://www.rent.com" + path + (f"/{filters}" if filters else ""))


def _mlslistings(place: Place) -> Address:
    # The Bay Area MLS's public site; its ZIP address was read live on 2026-11-26.
    if place.zip is None:
        return Address(None, "its search addresses need a ZIP")
    return Address(f"https://www.mlslistings.com/search/result/zip/{place.zip}/recentlySold")


def search_address(source: str, q: HomeQuery, town: Town | None = None) -> Address:
    """The first page to read on one site, or why the site is not asked.

    `town` is the city and state of a ZIP, as the ZIP's listings on the other sites state it.
    """
    builders = {
        "redfin": lambda: _redfin(q, q.place),
        "zillow": lambda: _zillow(q, q.place, town),
        "trulia": lambda: _trulia(q, q.place),
        "hotpads": lambda: _hotpads(q, q.place),
        "mlslistings": lambda: _mlslistings(q.place),
        "zumper": lambda: _zumper(q, q.place, town),
        "rentcom": lambda: _rentcom(q, q.place, town),
    }
    return builders[source]()
