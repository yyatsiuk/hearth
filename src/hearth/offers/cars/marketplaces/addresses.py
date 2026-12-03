"""Public search and listing URL shapes. Card links are evidence, never reads."""

import re
from dataclasses import dataclass
from urllib.parse import SplitResult, parse_qs, parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from pydantic import ValidationError

from hearth.offers.cars.contracts import CarQuery, ReadTarget
from hearth.offers.cars.marketplaces.model_forms import model_form
from hearth.offers.cars.vin import normalize_vin

_SLUG = r"[a-z0-9]+(?:-[a-z0-9]+)*"
_CITY = rf"{_SLUG}-[a-z]{{2}}"
_ID = r"[0-9]{1,16}"
_VIN = r"[a-hj-npr-z0-9]{17}"
_NAT = r"[0-9]{1,9}"
_ZIP = r"[0-9]{5}"
_WORDS = r"[a-zA-Z0-9]+(?:[ +.-][a-zA-Z0-9]+){0,6}"
_YEAR = r"[0-9]{4}"
_UNDER = rf"cars-under-{_NAT}"
# Autotrader moves a price ceiling (cars-under-N) and a single model year into the path.
_PROMOTED = rf"/cars-for-sale/(?:(?P<a>{_YEAR})/(?:{_UNDER}/)?|{_UNDER}/(?:(?P<b>{_YEAR})/)?)?"
_AUTO_LIST = rf"{_PROMOTED}{_SLUG}/{_SLUG}/{_CITY}/?"
_TRUE_LIST = rf"/used-cars-for-sale/listings/{_SLUG}/{_SLUG}/location-{_CITY}/?"
_HOSTS = {
    "autotempest": "autotempest.com",
    "autolist": "autolist.com",
    "autotrader": "autotrader.com",
    "truecar": "truecar.com",
    "cargurus": "cargurus.com",
    "cars_com": "cars.com",
    "iseecars": "iseecars.com",
    "carsforsale": "carsforsale.com",
    "hemmings": "hemmings.com",
    "craigslist": "craigslist.org",
    "carvana": "carvana.com",  # link only, as an originating AutoTempest platform
}
_INVENTORY = {
    "autotempest": r"/results/?",
    "autolist": rf"/{_SLUG}-{_SLUG}-{_CITY}/?",
    "autotrader": _AUTO_LIST,
    "truecar": _TRUE_LIST,
    "cargurus": rf"/Cars/l-Used-{_SLUG}-d{_ID}_L{_ID}/?",
    "cars_com": r"/shopping/results/?",
    "iseecars": rf"/used_cars-t{_ID}-used-{_SLUG}/?",
    "carsforsale": rf"/{_SLUG}-for-sale-C{_ID}/?",
    "hemmings": r"/classifieds/cars-for-sale/?",
    "craigslist": rf"/search/(?:cta|city/{_CITY})/?",
}
_DETAILS = {
    "autotrader": rf"/cars-for-sale/vehicle/({_ID})/?",
    "truecar": rf"/used-cars-for-sale/listing/({_VIN})/[0-9]{{4}}-{_SLUG}/?",
    # A plain public read of /Cars/listing/<id> printed its year, ask, mileage, VIN and place
    # in the page head (2026-11-26), so search rows' CarGurus links are read like /details/.
    "cargurus": rf"/(?:details|Cars/listing)/({_ID})/?",
    "cars_com": r"/vehicledetail/([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})/?",
    "carvana": rf"/vehicle/({_ID})/?",
    "hemmings": rf"/classifieds/listing/[0-9]{{4}}-{_SLUG}-({_ID})/?",
}
_FILTERS = {
    "autotempest": dict.fromkeys(("make", "model"), _WORDS)
    | dict.fromkeys(
        ("minyear", "maxyear", "minprice", "maxprice", "minmiles", "maxmiles", "radius"), _NAT
    )
    | {"zip": _ZIP},
    "autotrader": dict.fromkeys(
        (
            "startYear",
            "endYear",
            "minMileage",
            "maxMileage",
            "minPrice",
            "maxPrice",
            "searchRadius",
        ),
        _NAT,
    )
    | {"zip": _ZIP},
    "truecar": dict.fromkeys(("yearLow", "yearHigh", "searchRadius"), _NAT),
    "cars_com": dict.fromkeys(
        (
            "year_min",
            "year_max",
            "list_price_min",
            "list_price_max",
            "mileage_min",
            "mileage_max",
            "maximum_distance",
        ),
        _NAT,
    )
    | {"zip": _ZIP, "stock_type": r"used|new|all", "makes[]": _SLUG, "models[]": _SLUG},
    "craigslist": dict.fromkeys(
        (
            "search_distance",
            "radius",
            "min_price",
            "max_price",
            "min_auto_year",
            "max_auto_year",
            "min_auto_miles",
            "max_auto_miles",
        ),
        _NAT,
    )
    | {"postal": _ZIP, "cat": r"cta", "query": _WORDS},
}
# The ledger shows these as city-search state. Only the observed public coordinate pair is kept.
_AUTOLIST_FRAGMENT = {
    "latitude": r"47\.6221728763645",
    "longitude": r"-122\.32325536001",
    "limit": _NAT,
    "page": _NAT,
    "radius": _NAT,
    "sort_filter": r"distance:asc",
    "sort_new_cars_last": r"true|false",
    "makes[]": _WORDS,
    "vin": _VIN,
}


@dataclass(frozen=True, slots=True)
class Address:
    url: str
    listing_id: str | None
    origin_zip: str | None = None


def _params(raw: str, patterns: dict[str, str], *, autolist: bool = False) -> dict[str, str] | None:
    result: dict[str, str] = {}
    for key, value in parse_qsl(raw, keep_blank_values=True):
        pattern = patterns.get(key)
        if autolist and re.fullmatch(rf"make_models\[{_WORDS}\]\[\]", key):
            pattern = _WORDS
        if not pattern or key in result or re.fullmatch(pattern, value, re.I) is None:
            return None
        result[key] = value
    return result


def _parts(source: str, url: str) -> SplitResult | None:
    if len(url) > 2048:
        return None
    try:
        clean = ReadTarget(source=source, url=url, role="subject").url
    except ValidationError:
        return None
    parts = urlsplit(clean)
    host = parts.netloc.removeprefix("www.")
    if host == _HOSTS[source]:
        return parts
    if source == "craigslist" and re.fullmatch(rf"{_SLUG}\.craigslist\.org", host):
        return parts
    return None


def _autolist(parts: SplitResult) -> Address | None:
    params = _params(parts.fragment, _AUTOLIST_FRAGMENT, autolist=True)
    if parts.query or params is None:
        return None
    slug_path = "-" + parts.path.strip("/").casefold() + "-"
    if {"latitude", "longitude"} & params.keys() and not slug_path.endswith("-seattle-wa-"):
        return None
    for key, value in params.items():
        # Fragment make/model labels must agree with the public city/model route.
        if key == "makes[]" or key.startswith("make_models["):
            slug = value.casefold().replace(" ", "-")
            if f"-{slug}-" not in slug_path:
                return None
        if key.startswith("make_models["):
            make = key.removeprefix("make_models[").removesuffix("][]")
            if not slug_path.startswith("-" + make.casefold().replace(" ", "-") + "-"):
                return None
    vin = normalize_vin(params.get("vin", ""))
    return Address(parts.geturl(), vin)


def _inventory(source: str, parts: SplitResult) -> Address | None:
    if not re.fullmatch(_INVENTORY.get(source, r"(?!)"), parts.path, re.I):
        return None
    if source == "autolist":
        return _autolist(parts)
    if source == "craigslist" and re.fullmatch(r"search=[0-9]+~gallery~[0-9]+", parts.fragment):
        parts = parts._replace(fragment="")
    params = _params(parts.query, _FILTERS.get(source, {}))
    if parts.fragment or params is None:
        return None
    if source == "craigslist" and "/city/" in parts.path and params.get("cat") != "cta":
        return None
    return Address(parts.geturl(), None, params.get("zip"))


def address(source: str, url: str, *, card_link: bool = False) -> Address | None:
    parts = _parts(source, url)
    if parts is None:
        return None
    detail = re.fullmatch(_DETAILS.get(source, r"(?!)"), parts.path, re.I)
    if source == "truecar" and detail is None:
        detail = re.fullmatch(rf"/used-cars-for-sale/listing/({_VIN})/?", parts.path, re.I)
    if detail:
        allowed = {"zip": _ZIP} if source == "cargurus" else {}
        params = _params(parts.query, allowed)
        if not card_link and (parts.fragment or params is None):
            return None
        zip_values = [v for k, v in parse_qsl(parts.query) if k == "zip" and re.fullmatch(_ZIP, v)]
        # Both publishers' card links name the ZIP the card's distance was computed from.
        linked = source in {"cargurus", "autotrader"}
        origin = zip_values[0] if linked and len(zip_values) == 1 else None
        listing_id = detail[1].upper() if source == "truecar" else detail[1].lower()
        path = parts.path.rstrip("/") + ("/" if source == "truecar" else "")
        return Address(
            urlunsplit(("https", "www." + _HOSTS[source], path, "", "")), listing_id, origin
        )
    return _inventory(source, parts)


def listing_link(source: str, url: str, base: str) -> Address | None:
    try:
        absolute = urljoin(base, url)
    except ValueError:
        return None
    bound = address(source, absolute, card_link=True)
    return bound if bound and bound.listing_id else None


def _promoted(path: str) -> tuple[str, str | None]:
    """The path without the price and model year Autotrader promotes into it, and that year."""
    match = re.match(_PROMOTED, path)
    if match is None:
        return path, None
    return "/cars-for-sale/" + path[match.end() :], match["a"] or match["b"]


def _single_year(url: str) -> str | None:
    years = parse_qs(urlsplit(url).query)
    start, end = years.get("startYear", []), years.get("endYear", [])
    return start[0] if len(start) == 1 and start == end else None


def same_selector(source: str, requested: Address, landed: Address) -> bool:
    if requested.listing_id or landed.listing_id:
        return requested.listing_id == landed.listing_id
    before, after = (urlsplit(item.url).path.rstrip("/").casefold() for item in (requested, landed))
    if source == "autotrader":
        # Observed redirects move maxPrice, and one model year (startYear=endYear), into the
        # path. A landed year must be the one asked; a year asked in the path is never dropped.
        (before, asked), (after, year) = _promoted(before), _promoted(after)
        if year != asked and (asked or year != _single_year(requested.url)):
            return False
    if source in {"autotrader", "truecar"}:
        # The two admitted city routes put the model immediately before the city selector.
        def vehicle_path(path: str) -> tuple[str, str, str]:
            prefix, model, city = path.rsplit("/", maxsplit=2)
            return prefix, model.replace("-", ""), city

        return vehicle_path(before) == vehicle_path(after)
    return before == after or source == "craigslist"


def dropped_model(requested: str, landed: str) -> bool:
    """The publisher sent a make/model/city search to its make/city page: no such model."""
    before, after = urlsplit(requested), urlsplit(landed)
    if (before.scheme, before.hostname) != (after.scheme, after.hostname):
        return False
    asked, got = ([s for s in p.path.casefold().split("/") if s] for p in (before, after))
    return len(asked) >= 3 and got == [*asked[:-2], asked[-1]]


def same_request(requested: Address, initial: Address) -> bool:
    def components(item: Address) -> tuple[str, str, list[tuple[str, str]], list[tuple[str, str]]]:
        parts = urlsplit(item.url)
        return (
            parts.netloc.removeprefix("www."),
            parts.path.rstrip("/"),
            sorted(parse_qsl(parts.query)),
            sorted(parse_qsl(parts.fragment)),
        )

    return components(requested) == components(initial)


_BOUND_KEYS = {
    "autotempest": ("minyear", "maxyear", "minprice", "maxprice", "minmiles", "maxmiles"),
    "autotrader": ("startYear", "endYear", None, "maxPrice", None, "maxMileage"),
    "truecar": ("yearLow", "yearHigh", None, None, None, None),
}
# City selectors are explicit. The city's name alone never establishes the requested radius.
_CITY_BY_ZIP = {
    "98101": "seattle-wa",
    "90001": "los-angeles-ca",
    "75201": "dallas-tx",
    "94103": "san-francisco-ca",
    "10001": "new-york-ny",
}


def market_city(zip_code: str | None, place: str | None = None) -> str | None:
    return place or _CITY_BY_ZIP.get(zip_code or "")


def central_zip(place: str) -> str | None:
    slug = re.sub(r"[^a-z0-9]+", "-", place.casefold()).strip("-")
    return next((zip_code for zip_code, city in _CITY_BY_ZIP.items() if city == slug), None)


def search_url(source: str, q: CarQuery, *, alternate: bool = False) -> str | None:
    if not alternate and source == "hemmings" and q.effective_market == "enthusiast" and not q.zip:
        return "https://www.hemmings.com/classifieds/cars-for-sale"
    if source not in _BOUND_KEYS or q.effective_market not in {None, "used"}:
        return None
    make = (q.make or "").lower().replace(" ", "-")
    model = model_form(source, q.model or "", alternate=alternate)
    if not model or not re.fullmatch(_SLUG, make):
        return None
    city = market_city(q.zip, q.place)
    params: dict[str, str | int] = {}
    if source == "autotempest":
        path = "/results"
        params.update(make=make.replace("-", ""), model=model)
    elif city and source == "autotrader":
        path = f"/cars-for-sale/{make}/{model}/{city}"
    elif city:
        path = f"/used-cars-for-sale/listings/{make}/{model}/location-{city}/"
    else:
        return None
    if q.zip and source != "truecar":
        params["zip"] = q.zip
    if q.radius_mi is not None:
        params["radius" if source == "autotempest" else "searchRadius"] = q.radius_mi
    bounds = (
        *(q.years or (None, None)),
        *(q.price_usd or (None, None)),
        *(q.miles or (None, None)),
    )
    params.update(
        (name, bound)
        for name, bound in zip(_BOUND_KEYS[source], bounds, strict=True)
        if name is not None and bound is not None
    )
    return f"https://www.{_HOSTS[source]}{path}?{urlencode(params)}"
