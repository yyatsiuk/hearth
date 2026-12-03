"""Spellings shared by passage ranking and the notice about the text read."""

import re
from functools import lru_cache

from hearth.search.words import has_unspaced

# CLDR number symbols (UTS #35, Numbers): grouping may be a comma, period, space
# (including narrow no-break space), or apostrophe. Never join across a line or
# take the middle of a longer number or a dotted identifier.
_LEFT = r"(?<![\w.])(?<!\d[,'\u2019])"
_RIGHT = r"(?!\w|[.,'\u2019]\d)"
_SPACE = r"[ \u00a0\u202f]"
_NUMBER = (
    r"(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d{1,3}(?:\.\d{3})+(?:,\d+)?|"
    rf"\d{{1,3}}(?:(?:{_SPACE}|['\u2019])\d{{3}})+(?:[.,]\d+)?|\d+[.,]\d+)"
)
# A dotted release with a prerelease suffix is not an amount. A plain number
# before a hyphenated label (Linha 1-Azul) still names that number.
NUMBER_GROUPS = _LEFT + _NUMBER + _RIGHT + rf"(?![-+][a-zA-Z]|{_SPACE}\d{{3}}(?!\d))"
_GROUPED = re.compile(NUMBER_GROUPS)
_HANGUL = re.compile(r"[\u1100-\u11ff\u3130-\u318f\uac00-\ud7af]")


def grouped_digits(text: str) -> str:
    return _GROUPED.sub(lambda m: "".join(c for c in m[0] if c.isdecimal()), text)


def number_pattern(term: str) -> str | None:
    digits = grouped_digits(term)
    return _LEFT + re.escape(digits) + _RIGHT if digits.isdecimal() else None


def substring_word(term: str) -> bool:
    # Korean separates phrases with spaces, but nouns are compounded without one
    # (Unicode Standard, ch. 18, Hangul). The complete query word still occurs inside.
    return has_unspaced(term) or _HANGUL.search(term) is not None


# Snowball German, step 1: https://snowballstem.org/algorithms/german/stemmer.html
# Strip one noun inflection, retaining at least five letters. Only a word prefix
# qualifies (Gebühr in Gebührenrahmen); an incidental interior fragment does not.
_SUFFIX = re.compile(r"(?:ern|em|en|er|es|e|s)$", re.I)
_GERMAN = re.compile(r"[äöüßÄÖÜ]|\b(?i:der|die|das|im|zum|zur)\s+[A-ZÄÖÜ]|\b(?i:und|für)\b")


@lru_cache(maxsize=256)
def _noun_prefix(term: str) -> re.Pattern[str] | None:
    if not term.isalpha() or len(term) < 5:
        return None
    stem = _SUFFIX.sub("", term)
    if len(stem) < 5:
        stem = term
    return re.compile(r"(?<!\w)" + re.escape(stem) + r"[^\W\d_]*\b", re.I)


def german_form(term: str, read: str) -> str | None:
    pattern = _noun_prefix(term)
    if pattern and (match := pattern.search(read)) and _GERMAN.search(read):
        return match[0]
    return None
