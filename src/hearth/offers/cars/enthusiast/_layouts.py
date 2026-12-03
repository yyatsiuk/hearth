"""Label fields on the flattened public archive and IAA inventory layouts."""

import re
from dataclasses import replace

from hearth.offers.cars.enthusiast._markdown import Label, Section, cells, clean

_ID = re.compile(r"(?:(iaa|iaai|copart)\s*#\s*)?(\d{6,12})(?:\s*Lane/Item:.*)?", re.I)
_ARCHIVE_BANNER = re.compile(
    r"You are watching archived offer\.\s+Auction ended\s+(.+?)\.?$",
    re.I,
)
_VIN = re.compile(r"[A-HJ-NPR-Z0-9]{17}", re.I)
_MASKED = re.compile(r"[A-HJ-NPR-Z0-9]{5,16}[*•]{1,12}", re.I)
_IAA_BRANCH = re.compile(r"(?:ACE - )?([A-Za-z .'-]{1,35}\s+\([A-Za-z ]{2,20}\))")
_IAA_ODOMETER = re.compile(r"\d{1,3}(?:,\d{3})*(?:\s+mi)", re.I)
_IAA_DAMAGE = re.compile(
    r"(?:Left (?:Front|Rear|Side)|Right (?:Front|Rear|Side)|"
    r"Front End|Rear End|Left Side|Right Side|Rollover|Hail|Theft|Flood|Mechanical)",
    re.I,
)


def lot_id(raw: str) -> tuple[str | None, str] | None:
    match = _ID.fullmatch(raw)
    return (match[1], match[2]) if match else None


def iaa_inventory(section: Section) -> Section:
    # The publisher displays stock and primary damage as the first and fourth items
    # in its first bare list. The odometer and yard start their own visible groups.
    if section.columns or len(section.lines) < 2:
        return section
    items = [
        (number, clean(line))
        for number, line in enumerate(section.lines[1:], section.start + 1)
        if line == "-" or line.startswith("- ")
    ]
    if not items or not _ID.fullmatch(items[0][1]):
        return section
    extras = [Label("Stock Number", items[0][1], items[0][0])]
    if len(items) >= 4 and _IAA_DAMAGE.fullmatch(items[3][1]):
        extras.append(Label("Primary Damage", items[3][1], items[3][0]))
    for number, item in items[1:]:
        if _IAA_ODOMETER.fullmatch(item):
            extras.append(Label("Odometer", item, number))
        elif branch := _IAA_BRANCH.fullmatch(item):
            extras.append(Label("Branch", branch[1], number))
        elif _MASKED.fullmatch(item):
            extras.append(Label("VIN", item, number))
    return replace(section, extra=tuple(extras))


def bidcars_record(section: Section, prefix: tuple[str, ...], start: int) -> Section:
    extras: list[Label] = []
    for number, line in section.visible():
        if _VIN.fullmatch(line) and section.lines[number - section.start].startswith("#"):
            extras.append(Label("VIN", line, number))
        if section.lines[number - section.start].startswith("[") and line.casefold() in {
            "copart",
            "iaa",
            "iaai",
        }:
            extras.append(Label("Auction", line, number))
        if match := _ARCHIVE_BANNER.fullmatch(line):
            extras.append(Label("Auction Ended", match[1], number))
    # Some reads emit the archived-offer notice before the vehicle header.
    for offset, raw in enumerate(prefix, start):
        if match := _ARCHIVE_BANNER.fullmatch(clean(raw)):
            extras.append(Label("Auction Ended", match[1], offset))
    return replace(section, extra=tuple(extras))


def archive_table(lines: tuple[str, ...], start: int) -> Section | None:
    # The source can place Similar Lots before the requested Basic Information table.
    headings = [
        index
        for index, line in enumerate(lines)
        if tuple(map(clean, cells(line))) == ("Basic Information", "Basic Information")
    ]
    if len(headings) != 1:
        return None
    index = headings[0]
    end = next(
        (offset for offset in range(index + 1, len(lines)) if not cells(lines[offset])), len(lines)
    )
    section = Section("", start + index, lines[index:end])
    if year := section.one("Year"):
        brand, model = section.one("Brand", "Make"), section.one("Model")
        if re.fullmatch(r"(?:18|19|20)\d{2}", year.value) and brand and model:
            return replace(section, title=f"{year.value} {brand.value} {model.value}")
    preceding = next(
        (
            clean(line)
            for line in lines[:index]
            if line.startswith("#") and re.match(r"(?:18|19|20)\d{2}\s", clean(line))
        ),
        "",
    )
    return replace(section, title=preceding)
