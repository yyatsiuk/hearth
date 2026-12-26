"""An "ok" page that is almost empty although its address or its own words promise more."""

import re
from urllib.parse import unquote, urlsplit

from hearth.engine.detect.refusal import DENIED
from hearth.engine.extract.page_completeness import INCOMPLETE
from hearth.models import Document

# The page says why it is short: gone, or out of order. The person's Chrome gets the same.
_SAID_WHY = re.compile(
    r"\b(?:404|410|not\s+(?:be\s+)?found|no\s+longer|unavailable|not\s+available"
    r"|(?:does\s+not|doesn.t)\s+exist|discontinued|removed|expired|sold\s+out|maintenance"
    r"|try\s+again|went\s+wrong|too\s+many\s+requests|rate\s+limit)\b",
    re.I,
)
# The size `thin_content` names (engine/document/snapshot_reading.py).
_ALMOST_EMPTY = 50
# So many words in the address name one thing: a product or an article, not a section.
_NAMING_WORDS = 3
_WORD = re.compile(r"[a-z]{3,}")


def held_back(document: Document) -> bool:
    """Whether a page read as ok is almost empty where the site plainly holds more.

    One of three signs: the page is titled as a refusal, its content had not arrived, or its
    address names a thing in several words and the page has none of them.
    """
    if (
        not document.ok
        or document.content_type != "html"
        or document.tier != "browser"
        or document.stats.words >= _ALMOST_EMPTY
    ):
        return False
    text = document.markdown
    lines = (line.strip().lstrip("#").strip() for line in text.splitlines())
    heading = next((line for line in lines if line), "")
    if any(DENIED.fullmatch(name.strip()) for name in (document.title or "", heading)):
        return True
    shown = f"{document.title or ''}\n{text}"
    if _SAID_WHY.search(shown):
        return False
    if any(warning.startswith(INCOMPLETE) for warning in document.diagnostics.warnings):
        return True
    words = _naming_words(document.url)
    letters = [c for c in shown if c.isalpha()]
    # An address in Latin letters proves nothing about a page written in another script.
    latin = 2 * sum(c.isascii() for c in letters) >= len(letters)
    return len(words) >= _NAMING_WORDS and latin and not any(w in shown.lower() for w in words)


def _naming_words(url: str) -> frozenset[str]:
    """The words of the address's most telling path segment."""
    try:
        path = unquote(urlsplit(url).path).lower()
    except ValueError:
        return frozenset()
    return max(
        (frozenset(_WORD.findall(part)) for part in path.split("/")), key=len, default=frozenset()
    )
