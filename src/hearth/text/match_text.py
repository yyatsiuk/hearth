"""Plain spelling of inline scripts and Unicode forms for comparisons only."""

import re
from unicodedata import normalize

from hearth.text.ordinals import plain_ordinal

# CH4 and m2 can find CH₄ and m². Preserve an index on a numeric base so 10⁷
# cannot become the literal number 107 during lookup.
_MARKS = re.compile(r"([™℠]|(?<=\d)[⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻₀-₉₊₋]+)")
# Keep literal tags and markup in code. A fence may sit inside a block quotation;
# exiting that quotation also ends an unclosed fence.
_CODE = re.compile(
    r"^(?P<quote>(?: {0,3}>)*+) {0,3}"
    r"(?:(?P<backticks>`{3,}+)[^`\n]*|(?P<tildes>~{3,}+)[^\n]*)\n"
    r"(?s:.*?)(?:^(?P=quote) {0,3}(?(backticks)(?P=backticks)`*|(?P=tildes)~*)[ \t]*$"
    r"|^(?!(?P=quote))|\Z)"
    r"|(?<![\\`])(?P<ticks>`++)(?s:.*?)(?<!`)(?P=ticks)(?!`)"
    r"|^(?: {4}|\t)[^\n]*",
    re.M,
)
_TAG = re.compile(r"(?<!\\)</?su[bp]>")
_DESTINATION = r"\([^()\s]*(?:\([^()\s]*\)[^()\s]*)*\)"
LINK_TARGET = re.compile(r"\]" + _DESTINATION)
_LINK = re.compile(r"(?<!\\)\[(?P<label>[^\[\]\n]+)\]" + _DESTINATION)
_EMPHASIS = re.compile(r"(?<![\\*])(?P<stars>\*{1,3})(?P<label>[^\s*<>]+)(?P=stars)(?!\*)")
_FORMATTED_AFTER_DIGIT = re.compile(r"\d[.\-\u2010\u2011]?(?:\*|\[)")


def _joined_label(mark: re.Match[str]) -> str:
    text = mark.string
    value = mark["label"]
    if nested := _LINK.fullmatch(value) or _EMPHASIS.fullmatch(value):
        value = nested["label"]
    if _TAG.match(text, mark.end()) or text.endswith(("<sup>", "<sub>"), 0, mark.start()):
        return value
    # Ordinal endings may retain their original emphasis or link after the emitter
    # removes the script tag (1*st*). Never glue two printed numbers together.
    before = text[max(0, mark.start() - 120) : mark.start()]
    return value if plain_ordinal(before, value) else mark[0]


def _script_spelling(mark: re.Match[str]) -> str:
    # A tagged fractional power such as 10<sup>7.5</sup> is not the number 107.5.
    text = mark.string
    left = text[mark.start() - 1 : mark.start()]
    right = text[mark.end() : mark.end() + 1]
    starts_signed_power = mark[0][1] != "/" and right in {".", "+", "-", "\u2212"}
    if left.isdecimal() and (right.isdecimal() or starts_signed_power):
        return " "
    return ""


def _prose_spelling(text: str) -> str:
    if "](" in text:
        text = _LINK.sub(_joined_label, text)
    if "*" in text:
        text = _EMPHASIS.sub(_joined_label, text)
    return _TAG.sub(_script_spelling, text)


def compatible(text: str) -> str:
    if (
        "<sup>" in text
        or "<sub>" in text
        or (("*" in text or "](" in text) and _FORMATTED_AFTER_DIGIT.search(text))
    ):
        parts: list[str] = []
        start = 0
        for code in _CODE.finditer(text):
            parts.extend((_prose_spelling(text[start : code.start()]), code[0]))
            start = code.end()
        parts.append(_prose_spelling(text[start:]))
        text = "".join(parts)
    # A mark is a word boundary: NFKC alone joined "Switch™" into "SwitchTM" and
    # dropped the product's own row on the stored Walmart page.
    if text.isascii():
        return text
    if _MARKS.search(text):
        return "".join(
            part if i % 2 else normalize("NFKC", part) for i, part in enumerate(_MARKS.split(text))
        )
    return normalize("NFKC", text)
