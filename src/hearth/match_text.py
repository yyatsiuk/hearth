"""Unicode compatibility spelling for comparisons. Render from the source text."""

import re
from unicodedata import normalize

# CH4 and m2 can find CH₄ and m². Preserve an index on a numeric base so 10⁷
# cannot become the literal number 107 during lookup.
_MARKS = re.compile(r"([™℠]|(?<=\d)[⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻₀-₉₊₋]+)")


def compatible(text: str) -> str:
    # A mark is a word boundary: NFKC alone joined "Switch™" into "SwitchTM" and
    # dropped the product's own row on the stored Walmart page.
    if text.isascii():
        return text
    if _MARKS.search(text):
        return "".join(
            part if i % 2 else normalize("NFKC", part) for i, part in enumerate(_MARKS.split(text))
        )
    return normalize("NFKC", text)
