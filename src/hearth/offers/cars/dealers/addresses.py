"""Public address forms for the four retail publishers. No network access."""

import re
from dataclasses import dataclass
from typing import Literal
from urllib.parse import parse_qsl, urlencode, urlsplit

from hearth.offers.cars.contracts import CarQuery, ReadTarget
from hearth.offers.cars.dealers.carvana_search import filtered_path, filtered_vehicle
from hearth.offers.cars.marketplaces.addresses import market_city
from hearth.offers.cars.marketplaces.model_forms import model_form
from hearth.offers.cars.privacy import contact_path

Source = Literal["lithia", "autonation", "carmax", "carvana"]
Role = Literal["detail", "inventory"]
_NAME = r"[A-Za-z0-9]+(?:[ -][A-Za-z0-9]+)*"
_SLUG = r"[a-z0-9]+(?:-[a-z0-9]+)*"
_LITHIA = re.compile(r"/used/([A-Za-z0-9-]+)/(\d{4})-([A-Za-z0-9-]+)-([a-fA-F0-9]{32})\.htm")
_BRANDS = (
    "Alfa Romeo|Aston Martin|Land Rover|Mercedes-Benz|Rolls-Royce|AM General|Acura|Audi|"
    "Bentley|BMW|Buick|Cadillac|Chevrolet|Chrysler|Daewoo|Dodge|Ferrari|FIAT|Fisker|Ford|"
    "Freightliner|Genesis|Geo|GMC|Honda|HUMMER|Hyundai|INEOS|INFINITI|Isuzu|Jaguar|Jeep|"
    "Karma|Kia|Lamborghini|Lexus|Lincoln|Lotus|Lucid|Maserati|Mazda|McLaren|Mercury|MINI|"
    "Mitsubishi|Nissan|Oldsmobile|Polestar|Pontiac|Porsche|Ram|Rivian|Saab|Saturn|Scion|"
    "smart|Subaru|Suzuki|Tesla|Toyota|VinFast|Volkswagen|Volvo"
)
MAKES = tuple(_BRANDS.split("|"))


def slug(text: str) -> str:
    return text.lower().replace(" ", "-")


def model_slug(text: str) -> str:
    return slug(text).replace("-", "")


@dataclass(frozen=True)
class Address:
    role: Role
    make: str = ""
    model: str = ""
    item: str = ""
    year: int | None = None
    origin: str = ""


_MAKE_SLUGS = frozenset(map(slug, MAKES))


def _lithia(path: str, query: str) -> Address | None:
    if match := _LITHIA.fullmatch(path):
        make, year, vehicle, item = match.groups()
        if (
            not query
            and slug(make) in _MAKE_SLUGS
            and vehicle.lower().startswith(make.lower() + "-")
        ):
            return Address("detail", make, vehicle[len(make) + 1 :], item, int(year))
        return None
    if path != "/used-inventory/index.htm":
        return None
    return _lithia_inventory(query)


def _lithia_inventory(query: str) -> Address | None:
    try:
        pairs = parse_qsl(query, keep_blank_values=True, strict_parsing=True, max_num_fields=7)
    except ValueError:
        return None
    params = dict(pairs)
    if len(pairs) != len(params) or params.keys() - {
        "make",
        "model",
        "geoZip",
        "geoRadius",
        "year",
        "internetPrice",
        "odometer",
    }:
        return None
    make, model = params.get("make", ""), params.get("model", "")
    if slug(make) not in _MAKE_SLUGS or len(model) > 80 or not re.fullmatch(_NAME, model):
        return None
    if any(
        key in params and not re.fullmatch(pattern, params[key])
        for key, pattern in (("geoZip", r"[0-9]{5}"), ("geoRadius", r"[0-9]{1,4}"))
    ):
        return None
    for name in ("year", "internetPrice", "odometer"):
        if name in params and not _valid_range(params[name]):
            return None
    return Address("inventory", make, model, origin=params.get("geoZip", ""))


def _valid_range(text: str) -> bool:
    match = re.fullmatch(r"([0-9]{0,9})-([0-9]{0,9})", text)
    if not match or not any(match.groups()):
        return False
    return not all(match.groups()) or int(match[1]) <= int(match[2])


def address(source: Source, url: str) -> Address | None:
    if len(url) > 512 or re.search(r"[^!-~]|[\\#]", url):
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme != "https" or parts.netloc != f"www.{source}.com" or contact_path(parts.path):
        return None
    return _address_parts(source, parts.path, parts.query)


def _address_parts(source: Source, path: str, query: str) -> Address | None:
    if source == "lithia":
        return _lithia(path, query)
    if source == "carvana" and path == "/cars/filters":
        vehicle = filtered_vehicle(query)
        if vehicle and slug(vehicle[0]) in _MAKE_SLUGS:
            return Address("inventory", *vehicle)
        return None
    if source == "carmax" and path.startswith("/cars/") and query:
        if not _carmax_query(query):
            return None
    elif query:
        return None
    return _retail_path(source, path)


def _carmax_query(query: str) -> bool:
    try:
        pairs = parse_qsl(query, keep_blank_values=True, max_num_fields=4, strict_parsing=True)
    except ValueError:
        return False
    return len(dict(pairs)) == len(pairs) and all(
        (key == "year" and (_valid_range(v) or re.fullmatch(r"[0-9]{4}", v)))
        or (key in {"mileage", "price"} and re.fullmatch(r"[0-9]{1,9}", v))
        or (key == "location" and re.fullmatch(r"[a-z]{1,30}(?: [a-z]{1,30}){0,3} [a-z]{2}", v))
        for key, v in pairs
    )


def _retail_path(source: Source, path: str) -> Address | None:
    if source == "carmax":
        if item := re.fullmatch(r"/car/([0-9]{1,12})", path):
            return Address("detail", item=item[1])
        if car := re.fullmatch(rf"/cars/({_SLUG})/({_SLUG})", path):
            return Address("inventory", car[1], car[2]) if car[1] in _MAKE_SLUGS else None
    if source == "carvana" and (item := re.fullmatch(r"/vehicle/([0-9]{1,12})", path)):
        return Address("detail", item=item[1])
    prefix = "/cars-for-sale/" if source == "autonation" else "/cars/"
    if source in {"carvana", "autonation"} and path.startswith(prefix):
        family = path.removeprefix(prefix)
        for make in MAKES:
            marker = slug(make) + "-"
            if family.startswith(marker) and re.fullmatch(_SLUG, family[len(marker) :]):
                return Address("inventory", make, family[len(marker) :])
    return None


def _range(pair: tuple[int | None, int | None]) -> str:
    return "-".join(str(v) if v is not None else "" for v in pair)


def _inventory_path(source: Source, make: str, model: str, q: CarQuery) -> str:
    if source == "lithia":
        params = {"make": make, "model": model}
        if q.zip:
            params["geoZip"] = q.zip
        if q.radius_mi is not None:
            params["geoRadius"] = str(q.radius_mi)
        for key, pair in (("year", q.years), ("internetPrice", q.price_usd), ("odometer", q.miles)):
            if pair:
                params[key] = _range(pair)
        return "/used-inventory/index.htm?" + urlencode(params)
    if source == "carmax":
        params = {}
        if q.years:
            lo, hi = q.years
            params["year"] = str(hi) if lo == hi else _range(q.years)
        # Published CarMax price and mileage selectors are ceilings. Check floors on each car.
        for key, pair in (("price", q.price_usd), ("mileage", q.miles)):
            if pair and pair[1] is not None:
                params[key] = str(pair[1])
        # Public location links name a city and state; the store radius is not in those links.
        if city := market_city(q.zip, q.place):
            params["location"] = city.replace("-", " ")
        path = f"/cars/{slug(make)}/{model}"
        return path + ("?" + urlencode(params) if params else "")
    if q.years or q.price_usd or q.miles:
        # Carvana's public share filter names a model and min/max bounds; it ships nationwide.
        return filtered_path(make, model, q)
    return f"/cars/{slug(make)}-{model}"


def targets(source: Source, q: CarQuery, *, alternate: bool = False) -> tuple[ReadTarget, ...]:
    if q.urls:
        if alternate:
            return ()
        return tuple(
            ReadTarget(source=source, url=url, role=found.role)
            for url in q.urls
            if (found := address(source, url))
        )
    # AutoNation's public make/model form returned mixed inventory for a named model.
    if (
        source == "autonation"
        or (q.zip and q.kind != "listings")
        or q.vin
        or not q.make
        or not q.model
        or q.effective_market not in {None, "used"}
        or q.effective_state == "sold"
        or not (q.kind == "listings" or q.effective_topic == "median")
    ):
        return ()
    filtered = source == "carvana" and any((q.years, q.price_usd, q.miles))
    name = model_form("carvana_filter" if filtered else source, q.model, alternate=alternate)
    if not name:
        return ()
    make = next((m for m in MAKES if slug(m) == slug(q.make)), q.make)
    path = _inventory_path(source, make, name, q)
    url = f"https://www.{source}.com{path}"
    if address(source, url) is None:
        return ()
    return (ReadTarget(source=source, url=url, role="inventory"),)
