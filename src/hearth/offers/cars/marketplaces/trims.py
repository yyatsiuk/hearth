"""Read a trim from a card title or a labelled trim field.

A closed word list cannot keep up with trims: on the 2026-11-26 Dallas F-150 results 36 of
121 titles ("Lariat", "King Ranch", "Tremor") lost theirs. Where the title's make and model
boundary is known, everything after the model is the trim, less the body, cab, bed and
drivetrain words that describe the configuration rather than the trim.
"""

import re

_WORD = r"(?:[0-9]+/[0-9]+|[a-zA-Z0-9]+(?:[.'-][a-zA-Z0-9]+)*)"
WORDS = re.compile(rf"{_WORD}(?: {_WORD}){{0,9}}")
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
_CAB = r"(?:super ?crew|super|crew|regular|double|quad|extended|access|king|mega|club) cab"
_DRIVE = r"(?:all|four|front|rear|two)[ -]wheel[ -]drive"
# Configuration words, never a trim: drivetrain, cab, bed length and body style.
_DESCRIPTOR = re.compile(
    rf"(?:{_CAB}(?: pickup)?|supercrew|supercab|crewmax|{_DRIVE}|awd|fwd|rwd|4wd|2wd|4x4|4x2"
    r"|[0-9]+(?:\.[0-9]+)?(?: [0-9]+/[0-9]+)? ?ft|(?:short|long|standard) (?:bed|box)|styleside"
    r"|sedan|coupe|hatchback|wagon|convertible|suv|sport utility|pickup|minivan|van"
    r"|[24](?:d|dr|-door))",
    re.I,
)


def trim_label(text: str) -> str | None:
    """A trim badge made only of known trim words (the fallback without a model boundary)."""
    text = text.removeprefix("Trim: ").strip()
    if not WORDS.fullmatch(text):
        return None
    return (
        text
        if all(w.lower() in _TRIM_WORDS or _TRIM_CODE.fullmatch(w) for w in text.split())
        else None
    )


def _descriptor_end(words: list[str], start: int) -> int:
    # Longest configuration phrase starting at this word; the start itself when none.
    for end in range(min(len(words), start + 4), start, -1):
        if _DESCRIPTOR.fullmatch(" ".join(words[start:end])):
            return end
    return start


def title_trim(rest: str) -> str | None:
    """The words after a known model, less configuration words; keeps variant words."""
    text = " ".join(rest.split())
    if not text or not WORDS.fullmatch(text):
        return None
    words = text.split()
    kept: list[str] = []
    index = 0
    while index < len(words):
        end = _descriptor_end(words, index)
        if end == index:
            kept.append(words[index])
            index += 1
        else:
            index = end
    return " ".join(kept) or None
