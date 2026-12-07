"""Spellings shared by passage ranking and the notice about the text read."""

import re
from collections.abc import Iterator
from functools import lru_cache

from hearth.engine.content import CJK_RANGES, has_cjk
from hearth.text.words import has_unspaced

# Python counts both sides of "1円" or "入門Python" as word characters. Only the
# transition to or from a non-CJK letter or digit supplies an additional word edge.
_CJK = f"[{CJK_RANGES}]"
_OTHER = rf"[^\W_{CJK_RANGES}]"
_START = rf"(?<={_CJK})(?={_OTHER})"
_END = rf"(?<={_OTHER})(?={_CJK})"
_TRANSITION = re.compile(f"{_START}|{_END}")


def bounded(pattern: str, *, left: str = r"\w", right: str = r"\w") -> str:
    """Match at the caller's word edges or at a change of script."""
    return rf"(?:(?<!{left})|{_START})(?:{pattern})(?:(?!{right})|{_END})"


def separate_scripts(text: str) -> str:
    """Expose the same edges to lookups in space-separated words."""
    return text if text.isascii() or not has_cjk(text) else _TRANSITION.sub(" ", text)


# CLDR number symbols (UTS #35, Numbers): grouping may be a comma, period, space
# (including narrow no-break space), or apostrophe. Never join across a line or
# take the middle of a longer number or a dotted identifier.
_NUMBER_START = r"(?<!\d[,'\u2019])"
_NUMBER_END = r"(?![.,'\u2019]\d)"


def _number_edges(pattern: str) -> str:
    return _NUMBER_START + bounded(pattern, left=r"[\w.]") + _NUMBER_END


_SPACE = r"[ \u00a0\u202f]"
_NUMBER = (
    r"(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d{1,3}(?:\.\d{3})+(?:,\d+)?|"
    rf"\d{{1,3}}(?:(?:{_SPACE}|['\u2019])\d{{3}})+(?:[.,]\d+)?|\d+[.,]\d+)"
)
GROUPED_AMOUNT_WITH_UNIT = re.compile(rf"{_NUMBER}{_CJK}+")
# A dotted release with a prerelease suffix is not an amount. A plain number
# before a hyphenated label (Linha 1-Azul) still names that number.
_GROUP_END = rf"(?![-+][a-zA-Z]|{_SPACE}\d{{3}}(?!\d))"
# Preserve grouped spelling inside a mixed literal ("1.20元"). A numeric query
# can separately match the amount at the same printed position.
NUMBER_GROUPS = r"(?<![\w.])" + _NUMBER_START + _NUMBER + r"(?!\w)" + _NUMBER_END + _GROUP_END
_GROUPED = re.compile(NUMBER_GROUPS)
_PRINTED_NUMBER = re.compile(_number_edges(_NUMBER) + _GROUP_END + "|" + _number_edges(r"\d+"))
_CJK_DIGIT = re.compile(rf"{_CJK}\d|\d{_CJK}")
_HANGUL = re.compile(r"[\u1100-\u11ff\u3130-\u318f\uac00-\ud7af]")


def grouped_digits(text: str) -> str:
    return _GROUPED.sub(lambda m: "".join(c for c in m[0] if c.isdecimal()), text)


def has_attached_number(text: str) -> bool:
    return not text.isascii() and _CJK_DIGIT.search(text) is not None


def amount_pattern(term: str) -> str | None:
    """The complete printed amount and unit can be followed by more CJK text."""
    if not term[:1].isdecimal() or not has_attached_number(term):
        return None
    start = _NUMBER_START + rf"(?:(?<![\w.])|{_START})"
    if re.match(r"\d{3}(?!\d)", term):
        # "1 280円" is one price; the four digits in "2026 280円" cannot start a group.
        start += rf"(?:(?<!\d{_SPACE})|(?<=\d{{4}}{_SPACE}))"
    return start + re.escape(term)


@lru_cache(maxsize=256)
def _phrase_pattern(phrase: str, *, amounts: bool) -> re.Pattern[str]:
    if (
        amounts
        and (amount := amount_pattern(phrase))
        and (len(phrase.split()) == 1 or GROUPED_AMOUNT_WITH_UNIT.fullmatch(phrase))
    ):
        return re.compile(amount)
    pattern = bounded(r"\s+".join(map(re.escape, phrase.split())))
    if amounts and phrase[0].isdecimal():
        pattern = _NUMBER_START + r"(?<!\d\.)" + pattern
    if amounts and phrase[-1].isdecimal():
        pattern += _NUMBER_END + _GROUP_END
    return re.compile(pattern)


def matches_phrase(text: str, phrase: str, *, amounts: bool) -> bool:
    if amounts and phrase[0].isdecimal() and (digits := grouped_digits(phrase)).isdecimal():
        # A quoted group such as "280" cannot stand alone inside "価格1 280円".
        return (
            _phrase_pattern(digits, amounts=True).search(grouped_digits(separate_scripts(text)))
            is not None
        )
    return _phrase_pattern(phrase, amounts=amounts).search(text) is not None


def printed_numbers(text: str, wanted: frozenset[str]) -> Iterator[tuple[re.Match[str], str]]:
    """Return whole amounts at their printed offsets, keeping mixed literal terms intact."""
    for match in _PRINTED_NUMBER.finditer(text):
        digits = "".join(c for c in match[0] if c.isdecimal())
        if digits in wanted and (
            len(digits) > 1 or has_cjk(text[max(0, match.start() - 1) : match.end() + 1])
        ):
            yield match, digits


def number_pattern(term: str) -> str | None:
    digits = grouped_digits(term)
    return _number_edges(re.escape(digits)) if digits.isdecimal() else None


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


# PDF text can join a subscript to its base or leave a space between them.
SUBSCRIPT = re.compile(r"\b([A-Za-z])_([A-Za-z0-9]+)\b")


def assignment(name: str) -> re.Pattern[str]:
    symbol = SUBSCRIPT.sub(r"\1[_ \\t]*\2", name)
    return re.compile(rf"(?<!\w)({symbol})\s*=\s*[+\-\u2212]?\d")


def printed_subscript(name: str, read: str, markdown: str) -> str | None:
    if not (m := SUBSCRIPT.fullmatch(name)):
        return None
    joined = m[1] + m[2]
    if f"{m[1]}<sub>{m[2]}</sub>" in markdown and re.search(rf"\b{joined}\b", read):
        return joined
    found = assignment(name).search(read)
    return found[1] if found else None
