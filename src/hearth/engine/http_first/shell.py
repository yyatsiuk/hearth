"""A plain response that is the site's page template filled with stand-ins, not the page.

docs/DESIGN.md section 5, HTTP first. A shop can answer a request without a browser with
its page template and placeholder values, and draw the item in with scripts. Manufactum's
product page (2026-11-30) served "Loremi Psumloremip" as the heading, "00,00 €" as the
price and a frying pan's and raw denim's copy as the text, under an empty `<title>`; the
plain reading passed every other check (200, HTML, 207 words, no unfilled marker) and
answered an `evidence` call as the page.

The reading is a shell when it shows two of three signs, none of which knows the site:
- filler: its main heading is lorem-ipsum text, in whatever spelling;
- zero price: a price that is nothing but zeros among the lines under the main heading;
- nameless: the page's own name, its title less the site's name or, with no title, the
  words of the last segment of its address, shares no word with the reading.
One sign alone is not enough: a page about lorem ipsum, a free item or a tax table with a
$0 bracket, and a title that is a person's name the text never repeats show one each. On
the stored captures (2026-11-30: 335 browser readings, 21 plain responses that pass the
other checks, 181 article pages) no page showed two; one showed a zero price (a tax
bracket table) and one was nameless (a personal site titled with its owner's name).
"""

from __future__ import annotations

import re
import unicodedata
from urllib.parse import unquote, urlsplit

from hearth.engine.http_first.agreement import words
from hearth.models import Document

REASON = "placeholder"
# Lorem ipsum in its usual and scrambled spellings ("Loremi Psumloremip").
_FILLER = re.compile(r"lorem|ipsum|dolor\s+sit\s+amet|consectetur\s+adipisc", re.IGNORECASE)
_CURRENCY = (
    r"(?:[€$£¥₴₽₹₩₺]|zł|Kč|kr\b|грн|руб|円|元"  # noqa: RUF001 - Cyrillic currency words
    r"|\b(?:EUR|USD|GBP|PLN|UAH|JPY|CHF|CZK|SEK|NOK|DKK|BRL|CAD|AUD)\b)"
)
_ZERO = r"(?<![\d.,])0+(?:[.,]0+)?(?![\d.,]*\d)"
_ZERO_PRICE = re.compile(rf"{_CURRENCY}\s*{_ZERO}|{_ZERO}\s*{_CURRENCY}")
# The price of a product sits within a few lines of its heading (name, variant, quantity).
_PRICE_LINES = 8
_HEADING = re.compile(r"^(#{1,6}) +(.+)$")
_SUFFIX = re.compile(r"\.(?:html?|php|aspx?|jsp)$", re.IGNORECASE)
_GERMAN = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})
# A name needs two words of its own; one word is too easily shared or missed by chance.
_NAME_WORDS = 2
# The last line of the product facts that products.product_reading puts first.
_FACTS = "*Product facts from "


def _main_heading(lines: list[str]) -> int | None:
    """The index of the first top-level heading, else of the first heading of any level."""
    headings = [(i, match[1]) for i, line in enumerate(lines) if (match := _HEADING.match(line))]
    top = next((i for i, marks in headings if marks == "#"), None)
    return top if top is not None else (headings[0][0] if headings else None)


def _filler(lines: list[str], heading: int | None) -> bool:
    return heading is not None and _FILLER.search(lines[heading]) is not None


def _zero_price(lines: list[str], heading: int | None) -> bool:
    if heading is None:
        return False
    below = lines[heading + 1 : heading + 1 + _PRICE_LINES]
    return any(_ZERO_PRICE.search(line) for line in below)


def _bare(word: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", word) if not unicodedata.combining(c))


def _forms(word: str) -> set[str]:
    """A word as written, without accents and with German umlauts spelled out (ü as ue)."""
    return {word, _bare(word), word.translate(_GERMAN)}


def _name(document: Document) -> tuple[list[str], bool]:
    """The words that name the page, and whether they come from its address.

    Its title's words; with no title, the words of the last segment of its address.
    """
    host = (urlsplit(document.final_url).hostname or "").casefold()
    titled = bool(document.title and document.title.strip())
    if titled:
        source = words(document.title or "")
    else:
        segments = [s for s in unquote(urlsplit(document.final_url).path).split("/") if s]
        source = words(_SUFFIX.sub("", segments[-1])) if segments else ()
    # The site's own name ("Manufactum" on manufactum.de) is on its template pages too.
    return [w for w in source if len(w) >= 3 and w.isalpha() and w not in host], not titled


def _nameless(document: Document, lines: list[str]) -> bool:
    name, from_address = _name(document)
    read_words = words("\n".join(lines))
    if len(name) < _NAME_WORDS or not read_words:
        return False
    # An address is written in Latin letters; a text in another script cannot share its words
    # (a Ukrainian shop's transliterated slug).
    latin = sum(_bare(word).isascii() for word in read_words)
    if from_address and latin * 2 < len(read_words):
        return False
    read: set[str] = set()
    for word in read_words:
        read |= _forms(word)
    return not any(_forms(word) & read for word in name)


def _page_lines(document: Document) -> list[str]:
    """The reading's own lines, without the product facts its declared data put first."""
    lines = [line.strip() for line in document.markdown.splitlines() if line.strip()]
    if document.meta.get("product_source"):
        # The facts come from the head's metadata (products.py), not from the page's text.
        end = next((i for i, line in enumerate(lines) if line.startswith(_FACTS)), None)
        return lines[end + 1 :] if end is not None else lines
    return lines


def shell_reading(document: Document) -> bool:
    """Whether a reading shows two of the three signs of a filled-in page template."""
    lines = _page_lines(document)
    heading = _main_heading(lines)
    signs = (
        _filler(lines, heading),
        _zero_price(lines, heading),
        _nameless(document, lines),
    )
    return sum(signs) >= 2
