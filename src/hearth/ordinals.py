"""Ordinal suffixes that publishers raise on a numeral in running text."""

import re

# The numeric spelling, including a publisher's abbreviation dot or Russian ending hyphen.
_NUMBER = re.compile(r"(?<![\w.])(\d+)([.\-\u2010\u2011]?)$")
_ROMAN = re.compile(r"(?<!\w)[IVXLCDM]+$")
_HYPHENS = ("-", "\u2010", "\u2011")
_ORDINAL = {
    "st", "nd", "rd", "th", "er", "ers", "re", "res", "ère", "ères", "e", "es",
    "ème", "èmes", "eme", "emes", "ième", "ièmes", "ste", "de", "º", "ª", "°", ".",
}  # fmt: skip
_ROMANCE = {"a", "o", "as", "os"}
_RUSSIAN = {"й", "я", "е", "м", "ю", "х", "го", "му", "ми"}  # noqa: RUF001


def plain_ordinal(before: str, ending: str, lang: str = "") -> bool:
    """Whether the raised letters spell an ordinal on this numeral in prose."""
    number = _NUMBER.search(before)
    if number is None:
        # French centuries may also use a Roman numeral (XXe). Leave an unknown X^e scoped.
        return lang == "fr" and ending in {"e", "es", "er", "re"} and bool(_ROMAN.search(before))
    separator = number[2]
    if separator in _HYPHENS:
        return ending in _RUSSIAN
    if ending.startswith(_HYPHENS):
        return not separator and ending[1:] in _RUSSIAN
    if ending in _ORDINAL:
        return True
    # Bare a/o can be algebraic exponents. An ordinal dot or language identifies them.
    if ending in _ROMANCE:
        return separator == "." or lang in {"es", "pt", "it"}
    return lang == "fr" and number[1] == "2" and ending in {"d", "ds", "des"}
