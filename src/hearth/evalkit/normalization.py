"""Canonical matching rules shared by the scorer and case ground-truth verifier."""

import re
import unicodedata

# Typographic quotes, dashes, minus, no-break space, zero-width space, soft hyphen.
FOLD = {
    0x2018: "'", 0x2019: "'", 0x201C: '"', 0x201D: '"', 0x2013: "-", 0x2014: "-",
    0x2212: "-", 0x00A0: " ", 0x200B: "", 0x00AD: "",
}  # fmt: skip
SYNTAX = re.compile(r"[*_`~|\\#>]")


def strip_links(text: str) -> str:
    """Replace `[label](target)` and `![alt](src)` with the label.

    Targets are matched with balanced parentheses, because real URLs and link titles
    contain them: `[OS](https://en.wikipedia.org/wiki/OS_(disambiguation) "OS (x)")`.
    """
    out: list[str] = []
    i = 0
    while i < len(text):
        if text[i] == "[" or text.startswith("![", i):
            open_at = i + (1 if text[i] == "!" else 0)
            close = _matching(text, open_at, "[", "]")
            if close != -1 and text.startswith("(", close + 1):
                end = _matching(text, close + 1, "(", ")")
                if end != -1:
                    out.append(strip_links(text[open_at + 1 : close]))
                    i = end + 1
                    continue
        out.append(text[i])
        i += 1
    return "".join(out)


def _matching(text: str, start: int, opener: str, closer: str) -> int:
    depth = 0
    for i in range(start, min(len(text), start + 4000)):
        if text[i] == opener:
            depth += 1
        elif text[i] == closer:
            depth -= 1
            if depth == 0:
                return i
    return -1


def normalise(text: str) -> str:
    """The matching rule in evals/README.md. The scorer must use this same function."""
    text = unicodedata.normalize("NFKC", text).translate(FOLD)
    text = SYNTAX.sub("", strip_links(text))
    return re.sub(r"\s+", " ", text).strip().lower()


def squash(text: str) -> str:
    """`normalise` with all whitespace removed: is the content there at all?

    Recall is measured on squashed text, so a reader is not failed for spacing choices
    ("Helsinki / Finnland", a space after a link in Japanese). Spacing is scored on its
    own, as the share of found needles that also match under `normalise`.
    """
    return re.sub(r"\s+", "", normalise(text))
