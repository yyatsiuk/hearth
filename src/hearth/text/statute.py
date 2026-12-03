"""Printed provision identifiers, shared by heading extraction and focused reading."""

import re

from hearth.text.match_text import compatible

# Dotted, hyphenated and suffixed identifiers are indivisible (1947.12, 1100-1, 82a).
_NUMBER = r"[0-9]+(?:[.-][0-9]+)*(?:[a-zA-Z](?![a-zA-Z]))?"
_PREFIX = r"(?P<unit>section|s\.|§|art\.|article|regulation|стаття)\s*"
_REFERENCE = rf"(?:{_PREFIX}(?P<number>{_NUMBER})|第\s*(?P<article>[0-9]+)\s*条)"
_REF = re.compile(_REFERENCE, re.I)
_BARE = re.compile(_NUMBER)
_LEVELS = {"book": 1, "division": 2, "title": 3, "subtitle": 4, "chapter": 5, "subchapter": 5}
_DIVISION = re.compile(r"(book|division|title|subtitle|chapter|subchapter)\s+([0-9]+[a-z]?)", re.I)
_GROUP = rf"{_NUMBER}(?:(?:\s+(?:to|through|and)\s+|\s*[,\u2013\u2014-]\s*){_NUMBER})+"
_RANGE = re.compile(rf"sections?\s+({_GROUP})(?=\s|$)", re.I)


def caption_level(label: str) -> int | None:
    """An isolated, complete structural label; a citation inside a sentence is prose."""
    text = compatible(label).strip().rstrip(".")
    if _REF.fullmatch(text) or _RANGE.fullmatch(text):
        return 6
    division = _DIVISION.fullmatch(text)
    return _LEVELS[division[1].lower()] if division else None


def _identifier(match: re.Match[str]) -> tuple[str, str]:
    if match["article"]:
        return "article", match["article"]
    unit = match["unit"].casefold()
    if unit in {"s.", "§"}:
        unit = "section"
    elif unit in {"art.", "стаття"}:
        unit = "article"
    return unit, match["number"].casefold()


def requested(query: str) -> tuple[str, str] | None:
    text = compatible(query).strip()
    if ref := _REF.fullmatch(text):
        return _identifier(ref)
    return ("", text.casefold()) if _BARE.fullmatch(text) else None


def heading_id(title: str, *, top: bool) -> tuple[str, str] | None:
    """A leading identifier, or a top heading combining the law's name and § caption."""
    text = compatible(title)
    ref = _REF.match(text)
    if ref is None and top and (mark := text.find(" §")) >= 0:
        # A composite page heading names both code and provision. A navigation heading
        # such as "Changes over time for: § 19" merely ends in the reference.
        embedded = _REF.match(text, mark + 1)
        if embedded and text[embedded.end() :].strip(" .:-\u2013—"):
            ref = embedded
    if ref and _end_number(text, ref.end()):
        return _identifier(ref)
    bare = _BARE.match(text)
    if bare and _end_number(text, bare.end()):
        return "", bare[0].casefold()
    return None


def _end_number(text: str, end: int) -> bool:
    rest = text[end:]
    return (
        not rest
        or rest[0].isspace()
        or rest[0] in ".:\u2013—-"
        or rest[0].isalpha()
        or text[end - 1] == "条"
    )


def _number_order(value: str) -> tuple[int, str, str]:
    digits = value.rstrip("abcdefghijklmnopqrstuvwxyz")
    return len(digits), digits, value[len(digits) :]


def grouped_sections(title: str, number: str) -> bool:
    """Ranges use inclusive identifiers; commas and 'and' only enumerate their endpoints."""
    match = _RANGE.match(compatible(title))
    if not match:
        return False
    for part in re.split(r"\s*(?:,|\band\b)\s*", match[1].casefold()):
        ends = re.split(r"\s+(?:to|through|-)\s+|\s*[\u2013\u2014]\s*", part)
        if number in ends:
            return True
        if (
            len(ends) == 2
            and all(re.fullmatch(r"[0-9]+[a-z]?", n) for n in (*ends, number))
            and _number_order(ends[0]) < _number_order(number) < _number_order(ends[1])
        ):
            return True
    return False
