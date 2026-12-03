"""Where a posting is, as its text states it, and whether that fits the asked place."""

import re
from functools import lru_cache
from typing import Literal

from hearth.offers.cars import geo
from hearth.offers.homes.places import STATES
from hearth.offers.jobs.contracts import Place

Fit = Literal["in", "remote", "out", "unknown", "unlocated"]
City = tuple[str, str]
_CODES = {name.casefold(): code for code, name in STATES.items()}
_NAMES = "|".join(sorted((re.escape(n) for n in STATES.values()), key=len, reverse=True))
# A city is one to four capitalised words before its state, so "Hybrid work in San
# Francisco, CA" gives San Francisco (the lower-case "in" ends the run).
_CITY = re.compile(
    r"((?:[A-Z][A-Za-z.'-]*\s+){0,3}[A-Z][A-Za-z.'-]*)\s*,\s*"
    rf"({_NAMES}|[A-Z]{{2}})\b"
)
_REMOTE = re.compile(r"\bremote\b|\banywhere in the u\.?s\b|\bwork from home\b", re.I)
# Gazetteer names for the ways postings write some cities.
_ALIASES = {("NY", "new york city"): "new york", ("NY", "nyc"): "new york"}


_OR_REMOTE = re.compile(r"^(.+?)\s+or\s+remote$|^remote\s+or\s+(.+)$", re.I)


def destination(text: str) -> Place:
    """ "City, ST", a state, "remote", or "City, ST or remote"; ValueError otherwise."""
    value = " ".join(text.split())
    if value.casefold() in {"remote", "anywhere", "remote, us", "us remote"}:
        return Place(remote=True)
    if both := _OR_REMOTE.match(value):
        named = destination(both[1] or both[2])
        if named.city is None:
            raise ValueError("use City, ST or remote")
        return named.model_copy(update={"remote": True})
    if value.upper() in STATES:
        return Place(state=value.upper())
    if value.casefold() in _CODES:
        return Place(state=_CODES[value.casefold()])
    city, _, state = value.rpartition(",")
    code = state.strip().upper() if state.strip().upper() in STATES else None
    code = code or _CODES.get(state.strip().casefold())
    if not city.strip() or code is None:
        raise ValueError("use City, ST, a state or remote")
    return Place(city=" ".join(city.split()), state=code)


def cities(text: str | None) -> tuple[City, ...]:
    """Every "City, ST" a place line names, states written out folded to their codes."""
    found: list[City] = []
    for match in _CITY.finditer(text or ""):
        state = match[2] if match[2] in STATES else _CODES.get(match[2].casefold())
        if state:
            found.append((" ".join(match[1].split()), state))
    return tuple(dict.fromkeys(found))


# A remote board can carry a hybrid posting. Only a statement about this role counts:
# descriptions also discuss hybrid cloud products and other teams' arrangements.
_HYBRID_ROLE = re.compile(
    r"\b(?:(?:it|this) is a hybrid (?:role|position|job)\b|"
    r"(?:the|this) (?:role|position|job) is hybrid\b|"
    r"(?:workplace|work arrangement|work location|location type)\s*:\s*hybrid\b)",
    re.I,
)
_DAYS = (
    r"(?:at least )?(?:[1-7]|one|two|three|four|five|six|seven) days?"
    r"(?: (?:per|a|each) |\s*/\s*)week"
)
_IN_OFFICE = re.compile(
    rf"\b(?:office|on[- ]site)\s+(?P<after>{_DAYS})|"
    rf"(?P<before>{_DAYS})\s+(?:in (?:the |our )?office|on[- ]site)\b",
    re.I,
)
_REMOTE_OPTION = re.compile(r"\bor (?:fully )?remote\b|\bremote or hybrid\b", re.I)


_HYBRID_LOCATION = re.compile(r"^hybrid\b(?: work in\b)?[\s·,:|-]*", re.I)
_OPTIONAL = re.compile(
    r"\b(?:optional|voluntary|not (?:required|expected|mandatory)|(?:not|never) require|"
    r"must not|not have to|not need to|no requirement|no obligation|"
    r"if (?:you )?(?:prefer|wish|choose))\b",
    re.I,
)
_REQUIREMENT = re.compile(r"\b(?:requires?|required|must|expected to|expectations that)\b", re.I)
_REQUIRED_AFTER = re.compile(
    r"^\s*(?:(?:is|are|will be)\s+)?(?:required|mandatory|expected)\b", re.I
)


def _required_days(sentence: str) -> str:
    if _OPTIONAL.search(sentence):
        return ""
    for days in _IN_OFFICE.finditer(sentence):
        before = sentence[max(0, days.start() - 120) : days.start()]
        if _REQUIREMENT.search(before) or _REQUIRED_AFTER.search(sentence[days.end() :]):
            return (days["after"] or days["before"]).lower()
    return ""


def remote_board_place(description: str, location: str) -> tuple[str, bool]:
    """A role's explicit work arrangement outranks the name of the board listing it."""
    hybrid = bool(_HYBRID_LOCATION.match(location) and not _REMOTE_OPTION.search(location))
    schedule = ""
    for sentence in re.split(r"[.!?]\s+", description):
        if not _REMOTE_OPTION.search(sentence):
            hybrid = hybrid or bool(_HYBRID_ROLE.search(sentence))
            schedule = schedule or _required_days(sentence)
    if not hybrid and not schedule:
        return (f"Remote · {location}" if location else "Remote"), True
    label = "Hybrid" if hybrid else "Office attendance required"
    if schedule:
        label += f" ({schedule} in office)"
    place = _HYBRID_LOCATION.sub("", location)
    place = re.sub(r"^remote\b[\s·,:|-]*", "", place, flags=re.I)
    return (f"{label} · {place}" if place else label), False


def is_remote(text: str | None) -> bool:
    return bool(_REMOTE.search(text or ""))


def _name(city: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9 ]+", " ", city.casefold()).split())


# San Francisco's Census point is in the Pacific (the city counts the Farallon Islands), 46
# miles from Oakland's and nearest a Marin ZIP; its central ZIP (as car searches use) stands in.
_CENTRES = {("CA", "san francisco"): "94103"}


@lru_cache(maxsize=1024)
def _point(city: str, state: str) -> tuple[float, float] | None:
    name = _name(city)
    name = _ALIASES.get((state, name), name)
    if centre := _CENTRES.get((state, name)):
        return geo._points().get(("", centre))
    return geo._points().get((state, name))


def same_city(city: City, asked: City) -> bool:
    left, right = _name(city[0]), _name(asked[0])
    left = _ALIASES.get((city[1], left), left)
    right = _ALIASES.get((asked[1], right), right)
    return city[1] == asked[1] and left == right


def miles(named: tuple[City, ...], asked: City) -> float | None:
    """Straight-line miles from the asked city to the nearest city named; 0 for the city."""
    if any(same_city(c, asked) for c in named):
        return 0.0
    there = _point(*asked)
    found = [geo._distance(here, there) for c in named if (here := _point(*c)) and there]
    return min(found) if found else None


def _near(city: City, asked: City, radius_mi: int) -> bool | None:
    distance = miles((city,), asked)
    return None if distance is None else distance <= radius_mi


def fit(  # noqa: PLR0911 - one answer per shape of the asked place
    place: Place | None, radius_mi: int | None, named: tuple[City, ...], remote: bool
) -> Fit:
    """`in` the asked place, `remote`, `out`, or `unknown` when the posting does not say."""
    if place is None:
        return "in"
    if place.remote and (remote or place.city is None):
        return "in" if remote else ("out" if named else "unknown")
    if not named:
        return "remote" if remote else "unknown"
    if place.city is None:
        return "in" if any(c[1] == place.state for c in named) else _elsewhere(remote)
    asked = (place.city, str(place.state))
    if any(same_city(c, asked) for c in named):
        return "in"
    if not radius_mi:
        return _elsewhere(remote)
    near = [_near(c, asked, radius_mi) for c in named]
    if any(n is True for n in near):
        return "in"
    # A city the place points do not hold cannot be measured: said apart, not as elsewhere.
    return "unlocated" if any(n is None for n in near) else _elsewhere(remote)


def _elsewhere(remote: bool) -> Fit:
    return "remote" if remote else "out"
