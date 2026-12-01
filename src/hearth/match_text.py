"""Unicode compatibility spelling for comparisons. Render from the source text."""

import re
from unicodedata import normalize

_MARKS = re.compile("([™℠])")


def compatible(text: str) -> str:
    # A mark is a word boundary: NFKC alone joined "Switch™" into "SwitchTM" and
    # dropped the product's own row on the stored Walmart page.
    if "™" in text or "℠" in text:
        return "".join(
            part if i % 2 else normalize("NFKC", part) for i, part in enumerate(_MARKS.split(text))
        )
    return normalize("NFKC", text)
