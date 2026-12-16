"""Resolve public travel inputs locally and retain geographic qualifiers for offer checks."""

import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from hearth.offers.availability.airports import metro_code

_DATA = Path(__file__).parent
_AIRPORT = re.compile(
    r"\b(?:international )?(?:airport|airfield|aerodrome)\b|\binternational$", re.I
)
_CODE = re.compile(r"[A-Za-z]{3}")
_ANNOTATED = re.compile(r"(.+?)\s*\(([A-Za-z]{3})\)")
_STATE_NAMES = (
    "AL Alabama;AK Alaska;AZ Arizona;AR Arkansas;CA California;CO Colorado;CT Connecticut;"
    "DE Delaware;DC District of Columbia;FL Florida;GA Georgia;HI Hawaii;ID Idaho;IL Illinois;"
    "IN Indiana;IA Iowa;KS Kansas;KY Kentucky;LA Louisiana;ME Maine;MD Maryland;"
    "MA Massachusetts;MI Michigan;MN Minnesota;MS Mississippi;MO Missouri;MT Montana;"
    "NE Nebraska;NV Nevada;NH New Hampshire;NJ New Jersey;NM New Mexico;NY New York;"
    "NC North Carolina;ND North Dakota;OH Ohio;OK Oklahoma;OR Oregon;PA Pennsylvania;"
    "RI Rhode Island;SC South Carolina;SD South Dakota;TN Tennessee;TX Texas;UT Utah;"
    "VT Vermont;VA Virginia;WA Washington;WV West Virginia;WI Wisconsin;WY Wyoming"
)
_STATES = {
    label.casefold(): pair[:2].lower()
    for pair in _STATE_NAMES.split(";")
    for label in (pair[:2], pair[3:])
}


def _key(value: str) -> str:
    text = unicodedata.normalize("NFKD", value.casefold())
    return " ".join(
        re.findall(r"[^\W_]+", "".join(c for c in text if not unicodedata.combining(c)))
    )


@lru_cache(maxsize=1)
def _countries() -> dict[str, str]:
    aliases = {
        "uk": "gb",
        "great britain": "gb",
        "united kingdom": "gb",
        "britain": "gb",
        "south korea": "kr",
        "north korea": "kp",
        "american samoa": "as",
        "samoa": "ws",
        "democratic republic of the congo": "cd",
        "republic of the congo": "cg",
        "central african republic": "cf",
        "ivory coast": "ci",
        "myanmar": "mm",
        "burma": "mm",
        "eswatini": "sz",
        "swaziland": "sz",
        "timor leste": "tl",
        "cabo verde": "cv",
        "british virgin islands": "vg",
        "us virgin islands": "vi",
        "turks and caicos islands": "tc",
        "saint vincent and the grenadines": "vc",
        "saint martin": "mf",
        "sint maarten": "sx",
        "usa": "us",
        "united states of america": "us",
        "czechia": "cz",
        "turkiye": "tr",
    }
    for line in (_DATA / "countries.tab").read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#"):
            code, name = line.split("\t")
            aliases[code.lower()] = aliases[_key(name)] = code.lower()
            expanded = name.replace("&", "and").removeprefix("St ")
            if name.startswith("St "):
                expanded = "Saint " + expanded
            aliases[_key(expanded)] = code.lower()
    return aliases


@dataclass(frozen=True)
class StayPlace:
    city: str
    country: str = ""
    state: str = ""
    landmark: str = ""
    airport: str = ""

    @property
    def city_state(self) -> str:
        return f"{self.city}, {self.state.upper()}" if self.state else self.city


def place_parts(value: str) -> StayPlace:
    parts = [s.strip() for s in value.split(",")]
    country = state = ""
    if len(parts) > 1:
        last = _key(parts[-1])
        # Two-letter US state abbreviations are ordinary in City, ST. Use country names
        # where an ISO code (CA, DE, IN...) would also designate a US state.
        if last in _STATES and (
            len(last) == 2
            or last not in _countries()
            or any(row.state == _STATES[last] for row in _directory()[2].get(_key(parts[-2]), []))
        ):
            state, country = _STATES[last], "us"
            parts.pop()
        elif last in _countries():
            country = _countries()[last]
            parts.pop()
            if len(parts) > 1 and country == "us" and (state := _STATES.get(_key(parts[-1]), "")):
                parts.pop()
    return StayPlace(parts[-1], country, state, ", ".join(parts[:-1]))


@dataclass(frozen=True)
class _Airport:
    code: str
    city: str
    country: str
    state: str

    @property
    def city_state(self) -> str:
        # These metros include airports across the state line from the city they serve.
        return {"New York": "ny", "Washington": "dc"}.get(self.city, self.state)


@lru_cache(maxsize=1)
def _directory() -> tuple[
    dict[str, _Airport], dict[str, list[_Airport]], dict[str, list[_Airport]]
]:
    codes: dict[str, _Airport] = {}
    names: dict[str, list[_Airport]] = {}
    cities: dict[str, list[_Airport]] = {}
    for line in (_DATA / "airport_names.tsv").read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#"):
            code, city, country, state, labels = line.split("\t")
            entry = _Airport(code, city, country.lower(), state.lower())
            codes[code] = entry
            cities.setdefault(_key(city), []).append(entry)
            for name in labels.split("|"):
                names.setdefault(_key(name), []).append(entry)
    return codes, names, cities


def _airports(place: StayPlace) -> list[_Airport]:
    _, names, cities = _directory()
    value = city_key(place.city)
    short = city_key(_AIRPORT.sub("", value))
    named = names.get(value) or names.get(short)
    candidates = named or cities.get(short, [])
    return [
        entry
        for entry in candidates
        if (not place.country or place.country == entry.country)
        and (not place.state or place.state == (entry.state if named else entry.city_state))
    ]


def _code_at(code: str, place: StayPlace) -> str:
    if not place.country:
        return code
    known = _directory()[0].get(code)
    return (
        code
        if (
            known
            and known.country == place.country
            and (not place.state or known.state == place.state)
        )
        else ""
    )


def _resolve(value: str, *, metro: bool) -> str:
    place = place_parts(value)
    if place.landmark:
        return ""
    annotated = _ANNOTATED.fullmatch(place.city)
    if annotated:
        name, code = annotated[1], annotated[2].upper()
        named = _airports(StayPlace(name))
        return "" if named and all(row.code != code for row in named) else _code_at(code, place)
    if _CODE.fullmatch(place.city):
        return _code_at(place.city.upper(), place)
    rows = _airports(place)
    if metro and (code := metro_code(place.city)) and rows:
        return code
    return rows[0].code if len(rows) == 1 else ""


def endpoint(value: str, field: str, kind: str) -> str:
    code = _resolve(value, metro=kind != "car")
    if code and (kind != "car" or not metro_code(code)):
        return code
    rows = _airports(place_parts(value))
    alternatives = ", ".join(row.code for row in rows[:6])
    hint = f"one airport code ({alternatives})" if alternatives else "an airport code such as HNL"
    raise ValueError(f"{kind.capitalize()} lookup unsupported for {field} {value!r}. Use {hint}.")


def stay_place(value: str) -> StayPlace:
    place = place_parts(value)
    if not place.city or any(not part.strip() for part in value.split(",")):
        raise ValueError(f"Invalid destination {value!r}. Use a city such as 'Lisbon, Portugal'.")
    # A bare city stays a city. Only an airport label/code explicitly supplied by the
    # traveller changes a lodging search to the city served by that airport.
    if not place.landmark and (
        _AIRPORT.search(place.city)
        or _ANNOTATED.fullmatch(place.city)
        or (place.city.isupper() and _CODE.fullmatch(place.city))
    ):
        code = _resolve(value, metro=False)
        if airport := _directory()[0].get(code):
            return StayPlace(airport.city, airport.country, airport.city_state, airport=code)
        raise ValueError(
            f"Cannot resolve destination {value!r}. Use its city, e.g. 'Honolulu, HI'."
        )
    return place


def station(value: str) -> str:
    place = stay_place(value)
    countries = {"london": "gb", "paris": "fr"}
    if (
        not place.landmark
        and (country := countries.get(place.city.casefold()))
        and (not place.country or country == place.country)
    ):
        return place.city.title()
    return value


def city_key(value: str) -> str:
    key = _key(value)
    return {"new york city": "new york", "washington dc": "washington"}.get(key, key)


def matches_address(place: StayPlace, address: dict[str, object]) -> bool:
    locality = str(address.get("addressLocality", ""))
    region = str(address.get("addressRegion", ""))
    country = address.get("addressCountry", "")
    if isinstance(country, dict):
        country = country.get("name", "")
    return (
        city_key(locality) == city_key(place.city)
        and (not place.country or _countries().get(_key(str(country))) == place.country)
        and (not place.state or _STATES.get(_key(region)) == place.state)
    )


def same_locality(place: StayPlace, source: StayPlace) -> bool:
    """A city and all overlapping qualifiers must agree before accepting more evidence."""
    return (
        city_key(place.city) == city_key(source.city)
        and not (place.country and source.country and place.country != source.country)
        and not (place.state and source.state and place.state != source.state)
    )


def location_components(place: StayPlace, location: str, *, title: str = "") -> bool:
    """Allow a district preceding the hotel's city; do not accept a city in another state."""
    supplied = place_parts(location)
    active = place_parts(title)
    return same_locality(place, supplied) and (
        not place.state or place.state in (supplied.state, active.state)
    )
