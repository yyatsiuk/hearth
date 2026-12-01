"""Unicode compatibility spelling for comparisons. Render from the source text."""

from unicodedata import normalize


def compatible(text: str) -> str:
    return normalize("NFKC", text)
