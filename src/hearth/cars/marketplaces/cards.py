"""Split Hearth's Markdown into card-local evidence before matching links or facts."""

import re
from collections.abc import Iterator
from dataclasses import dataclass

from hearth.cars.contracts import CarQuery

_LINK = re.compile(r"(?<!!)\[((?:\\.|[^\]\\])*)\]\(<?([^\s()<>]+)>?\)")
_HEADING = re.compile(r"^(#{1,6})\s+")
_LINKED_HEADING = re.compile(r"^(Used|New|Certified(?: Pre-Owned)?)\s*\[#{1,6}\s+(?=\d{4}\s)", re.I)
_BULLET = re.compile(r"^(?:[-+*]|\d{1,4}[.)])\s+")
_FENCE = re.compile(r"^(`{3,}|~{3,})")
_SPLIT = re.compile(r"\s*[·|•]\s*")
_AUTO_TITLE = re.compile(r"(?:(Used|New|Certified(?: Pre-Owned)?)\s+)?(\d{4})\s+(.+)", re.I)
_WORD = r"[a-zA-Z0-9]+(?:[.'-][a-zA-Z0-9]+)*"
_WORDS = re.compile(rf"{_WORD}(?: {_WORD}){{0,9}}")
_MULTIWORD_MAKES = (
    "Alfa Romeo",
    "Aston Martin",
    "Austin Healey",
    "De Tomaso",
    "Land Rover",
    "Mercedes Benz",
    "Rolls Royce",
)
_MULTIWORD_MODELS = (
    "Bronco Sport",
    "Crown Signia",
    "Grand Cherokee L",
    "Grand Cherokee",
    "Grand Highlander",
    "Grand Wagoneer",
    "Land Cruiser",
    "Model 3",
    "Model S",
    "Model X",
    "Model Y",
    "Range Rover Sport",
    "Range Rover",
    "Transit Connect",
)
# Keep title suffixes and standalone trim badges in automotive vocabulary.
_TRIM_VOCABULARY = """
    automatic manual standard base premium plus sport sports limited touring platinum
    edition hybrid plug-in awd fwd rwd 2wd 4wd 4x2 4x4 coupe convertible roadster sedan
    hatchback wagon cab crew double regular supercrew diesel turbo electric gasoline
    nightshade off-road offroad luxury custom select performance classic signature
    ultimate competition package series long range rear wheel drive ev phev le se xle xse
    l le eco ce s sv sr sl rs lt ls ltz rst z71 ss xl xlt st gt gts gtx rt r/t sx ex lx
    si type r cpo trd pro gr sel trail trailhawk rubicon sahara overland latitude"""
_TRIM_WORDS = frozenset(_TRIM_VOCABULARY.split())
_TRIM_CODE = re.compile(r"(?:[amsx][1-9]|v[468]|\d{1,2}\.\d[lLtT]?)", re.I)
_SUBSECTIONS = {
    "price history": "price history",
    "dealer description": "dealer description",
    "dealer comments": "dealer description",
    "dealer's description": "dealer description",
    "more from the seller": "dealer description",
    "seller's description": "dealer description",
    "vehicle details": "listing",
    "vehicle specifications": "listing",
    "vehicle history": "listing",
    "pricing": "listing",
    "features and specs": "listing",
    "dealer information": "listing",
    "dealer info": "listing",
}
_BOUNDARY = re.compile(
    r"(?:similar|recommended|related|more) (?:cars|vehicles|listings)(?: near you)?|"
    r"filters|disclaimer|contact (?:the )?(?:seller|dealer)|results? \d+ of \d+",
    re.I,
)
_DETAIL_RECOMMENDATIONS = re.compile(
    r"(?:(?:view|see|shop) )?(?:more )?similar (?:cars|vehicles)(?: from (?:this|the) dealer)?",
    re.I,
)
INACTIVE = re.compile(
    r"(?:(?:this (?:car|vehicle|listing) )?(?:is |has been )?)"
    r"(?:sold|sale pending|pending sale|no longer available|listing removed)[.!]?",
    re.I,
)
_PLATFORMS = {
    "autotrader": "Autotrader",
    "autolist": "Autolist",
    "truecar": "TrueCar",
    "cargurus": "CarGurus",
    "cars.com": "Cars.com",
    "carvana": "Carvana",
}
_PLATFORM = re.compile(r"(?:(.+?) Results|Results from (.+?))(?:\s*\([\d,]+\))?", re.I)


@dataclass(frozen=True, slots=True)
class Line:
    text: str
    links: tuple[str, ...]
    indent: int
    heading: int
    bullet: bool


@dataclass(frozen=True, slots=True)
class Identity:
    year: int
    make: str
    model: str
    trim: str | None
    condition: str | None


@dataclass(frozen=True, slots=True)
class Card:
    identity: Identity
    title: Line
    details: tuple[Line, ...]
    prose: tuple[Line, ...]
    price_history: tuple[Line, ...]
    platform: str | None
    beyond_radius: bool


def lines(markdown: str) -> tuple[Line, ...]:
    result: list[Line] = []
    fence = ""
    for raw in markdown.splitlines():
        stripped = raw.strip()
        if match := _FENCE.match(stripped):
            if not fence:
                fence = match[1]
            elif match[1].startswith(fence):
                fence = ""
            continue
        if fence or not stripped or stripped.startswith((">", "![", "|", "<")):
            continue
        heading = _HEADING.match(stripped)
        bullet = _BULLET.match(stripped)
        content = _HEADING.sub("", _BULLET.sub("", stripped, count=1), count=1)
        # Autotrader can concatenate its condition badge with a linked heading.
        content = _LINKED_HEADING.sub(r"[\1 ", content, count=1)
        links = tuple(m[2] for m in _LINK.finditer(content))
        plain = _LINK.sub(r"\1", content).replace("**", "").replace("__", "")
        plain = re.sub(r"\\([\\*`_\[\]|<>&])", r"\1", plain)
        result.append(
            Line(
                " ".join(plain.strip("* ").split()),
                links,
                len(raw) - len(raw.lstrip()),
                len(heading[1]) if heading else 0,
                bool(bullet),
            )
        )
    return tuple(result)


def pieces(line: Line) -> list[str]:
    # AutoTempest puts the mileage and listing age in adjacent spans.
    text = re.sub(r"(\bmi\.)\s*(?=\d+\s+days?\b)", r"\1 · ", line.text, flags=re.I)
    return _SPLIT.split(text)


def trim_label(text: str) -> str | None:
    text = text.removeprefix("Trim: ").strip()
    if not _WORDS.fullmatch(text):
        return None
    return (
        text
        if all(w.lower() in _TRIM_WORDS or _TRIM_CODE.fullmatch(w) for w in text.split())
        else None
    )


def _name_prefix(remaining: str, candidates: tuple[str | None, ...]) -> str:
    for entry in candidates:
        if entry and (
            remaining.casefold() == entry.casefold()
            or remaining.casefold().startswith(entry.casefold() + " ")
        ):
            return remaining[: len(entry)]
    return remaining.split(" ", 1)[0]


def identity(text: str, q: CarQuery) -> Identity | None:
    text = _SPLIT.split(text, maxsplit=1)[0]
    text = re.sub(r"^(?:Sponsored(?: Ad| Listing)?)\s*[-:]\s*", "", text, flags=re.I)
    match = _AUTO_TITLE.fullmatch(text)
    if not match or not _WORDS.fullmatch(match[3]) or int(match[2]) < 1886:
        return None
    condition = match[1].casefold() if match[1] else None
    make = _name_prefix(match[3], (q.make, *_MULTIWORD_MAKES))
    rest = match[3][len(make) :].strip()
    if not rest:
        return None
    model = _name_prefix(rest, (q.model, *_MULTIWORD_MODELS))
    return Identity(
        int(match[2]),
        make,
        model,
        trim_label(rest[len(model) :].strip()),
        "used" if condition and condition.startswith("certified") else condition,
    )


def _card_end(data: tuple[Line, ...], start: int, q: CarQuery) -> int:
    title = data[start]
    for index in range(start + 1, len(data)):
        line = data[index]
        if title.bullet and line.indent <= title.indent:
            break
        if line.text.casefold().rstrip(":") in _SUBSECTIONS or INACTIVE.fullmatch(line.text):
            continue
        if line.heading or _BOUNDARY.fullmatch(line.text) or identity(line.text, q):
            break
    else:
        return len(data)
    return index


def _sections(card_lines: tuple[Line, ...]) -> dict[str, list[Line]]:
    result: dict[str, list[Line]] = {"listing": [], "dealer description": [], "price history": []}
    section = "listing"
    for line in card_lines:
        label, sep, rest = line.text.partition(":")
        if label.casefold() in _SUBSECTIONS:
            section = _SUBSECTIONS[label.casefold()]
            if sep and rest.strip():
                result[section].append(Line(rest.strip(), line.links, line.indent, 0, line.bullet))
            continue
        if section == "dealer description" and re.match(
            r"^Stock\s*#?:.*\bVIN\s*:", line.text, re.I
        ):
            result["listing"].append(line)
            continue
        result[section].append(line)
    return result


def autotrader_detail(data: tuple[Line, ...], q: CarQuery) -> Card | None:
    """A detail's H1 owns its feature and quote sections, separate from linked alternatives."""
    headings = [
        (index, car)
        for index, line in enumerate(data)
        if line.heading == 1 and (car := identity(line.text, q)) is not None
    ]
    if len(headings) != 1:
        return None
    start, car = headings[0]
    end = next(
        (
            index
            for index, line in enumerate(data[start + 1 :], start + 1)
            if (
                line.heading == 1
                or (line.heading and _BOUNDARY.fullmatch(line.text.rstrip(":")))
                or _DETAIL_RECOMMENDATIONS.fullmatch(line.text)
                or (line.links and identity(line.text, q))
            )
        ),
        len(data),
    )
    sections = _sections(data[start + 1 : end])
    return Card(
        car,
        data[start],
        tuple(sections["listing"]),
        tuple(sections["dealer description"]),
        tuple(sections["price history"]),
        None,
        False,
    )


def _conflicting_condition(car: Identity, details: list[Line]) -> bool:
    badges = {part.casefold() for line in details for part in pieces(line)}
    used = car.condition == "used" or bool(badges & {"used", "certified pre-owned"})
    new = car.condition == "new" or "new" in badges
    return used and new


def cards(data: tuple[Line, ...], q: CarQuery) -> Iterator[Card]:
    platform: str | None = None
    beyond_level = 0
    index = 0
    while index < len(data):
        line = data[index]
        if found := identity(line.text, q):
            end = _card_end(data, index, q)
            sections = _sections(data[index + 1 : end])
            index = end
            # Keep conflicting badges out of automated retail inventory scope inference.
            if (
                q.kind == "listings"
                and not q.urls
                and _conflicting_condition(found, sections["listing"])
            ):
                continue
            yield Card(
                found,
                line,
                tuple(sections["listing"]),
                tuple(sections["dealer description"]),
                tuple(sections["price history"]),
                platform,
                bool(beyond_level),
            )
            continue
        if line.heading and line.heading <= beyond_level:
            beyond_level = 0
        if line.text.casefold().rstrip(":") == "beyond radius":
            beyond_level = line.heading or 6
        if match := _PLATFORM.fullmatch(line.text.rstrip(":")):
            platform = _PLATFORMS.get((match[1] or match[2]).casefold())
        elif line.heading:
            platform = None
        index += 1


def prefix(data: tuple[Line, ...], q: CarQuery) -> tuple[Line, ...]:
    first = next((i for i, line in enumerate(data) if identity(line.text, q)), len(data))
    return data[:first]
