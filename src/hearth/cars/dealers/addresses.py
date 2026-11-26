"""Public address forms for the four retail publishers. No network access."""

import re
from dataclasses import dataclass
from typing import Literal
from urllib.parse import parse_qsl, urlencode, urlsplit

from hearth.cars.contracts import CarQuery, ReadTarget
from hearth.cars.privacy import contact_path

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
    return re.sub(r"^f-?([1-9][0-9]{2})(?=-|$)", r"f-\1", slug(text))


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
        pairs = parse_qsl(query, keep_blank_values=True, strict_parsing=True, max_num_fields=4)
    except ValueError:
        return None
    params = dict(pairs)
    if len(pairs) != len(params) or params.keys() - {"make", "model", "geoZip", "geoRadius"}:
        return None
    make, model = params.get("make", ""), params.get("model", "")
    if slug(make) not in _MAKE_SLUGS or len(model) > 80 or not re.fullmatch(_NAME, model):
        return None
    if "geoZip" in params and not re.fullmatch(r"[0-9]{5}", params["geoZip"]):
        return None
    if "geoRadius" in params and not re.fullmatch(r"[0-9]{1,4}", params["geoRadius"]):
        return None
    return Address("inventory", make, model, origin=params.get("geoZip", ""))


def address(source: Source, url: str) -> Address | None:
    if len(url) > 512 or re.search(r"[^!-~]|[\\#]", url):
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme != "https" or parts.netloc != f"www.{source}.com" or contact_path(parts.path):
        return None
    if source == "lithia":
        return _lithia(parts.path, parts.query)
    if parts.query:
        return None
    return _retail_path(source, parts.path)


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


def targets(source: Source, q: CarQuery) -> tuple[ReadTarget, ...]:
    if q.urls:
        return tuple(
            ReadTarget(source=source, url=url, role=found.role)
            for url in q.urls
            if (found := address(source, url))
        )
    # These are national make/model forms; AutoNation's tested form ignored the selector.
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
    if source == "lithia":
        path = "/used-inventory/index.htm?" + urlencode({"make": q.make, "model": q.model})
    elif source == "carmax":
        path = f"/cars/{slug(q.make)}/{slug(q.model)}"
    else:
        path = f"/cars/{slug(q.make)}-{slug(q.model)}"
    url = f"https://www.{source}.com{path}"
    if address(source, url) is None:
        return ()
    return (ReadTarget(source=source, url=url, role="inventory"),)
