"""A visitor-check page that is all the site returned: by its product's markers, or by its shape.

A check shows a title that says what it is doing and little else while a script works. A marker
alone never decides: many sites carry a check product's script and still serve their content, so
every rule here also requires that the page is short and says it is a check.
"""

import re
from collections.abc import Mapping

# A product's own paths and ids, matched in the lower-cased attribute values of the page
# (script and stylesheet sources, element ids). Anubis serves its page and script under
# /.within.website/x/cmd/anubis/ and names its data scripts anubis_*; Cerberus, a
# proof-of-work check in the same style, serves under /.cerberus/. The settle sampler
# uses the same strings (engine/browser/settle.py), so a check is waited for as one.
PRODUCTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Anubis", ("anubis_challenge", "/cmd/anubis/")),
    ("Cerberus", ("/.cerberus/",)),
)
MARKERS = tuple(marker for _, markers in PRODUCTS for marker in markers)
# The same markers as a CSS selector for the settle sampler (engine/browser/settle.py).
CHECK_SELECTOR = ",".join(
    f'[{attribute}*="{marker}" i]' for marker in MARKERS for attribute in ("id", "src", "href")
)
# Cerberus also says so in a response header on its check page.
_PRODUCT_HEADERS = (("x-cerberus-status", "challenge", "Cerberus"),)
# Pages that are not a check page by size: the product pages above hold 100-200 words.
SHORT_UNITS = 350
# A page that is only a check sentence and a few lines has far less than the product pages.
HOLDING_UNITS = 120
# Title or heading that says the page is checking the visitor (a whole sentence, not a
# mention): "Making sure you're not a bot!", "Checking if you are not a bot", "Are you a robot?".
_QUOTE = "['\u2019]"
_CHECK_SENTENCE = re.compile(
    rf"(?:making sure you{_QUOTE}?re not an? (?:bot|robot)"
    rf"|checking (?:if|that|whether) you(?:{_QUOTE}re| are) (?:not an? (?:bot|robot)|human)"
    rf"|are you an? (?:robot|bot|human)"
    rf"|(?:please )?verify(?:ing)? (?:that )?you(?:{_QUOTE}re| are) (?:a )?(?:human|not an? "
    r"(?:bot|robot))"
    r"|(?:one|a) moment,? please"
    r"|bot (?:check|verification)|human verification|browser verification)"
    r"[\s.!?…]*",
    re.I,
)
# What the check page of a proof-of-work product says besides its title.
_POW_TEXT = re.compile(
    r"not an? (?:bot|robot)|proof[- ]of[- ]work|\bpow challenge|browser checks?|difficulty:"
    r"|click (?:on )?the (?:flickering )?circle|ensure the security of your connection",
    re.I,
)
# A holding page says it is waiting: a progress word, a time to wait or an automatic reload.
_WAITING = re.compile(
    r"\bloading\b|\bcalculating\b|\bplease wait\b|\bfew seconds\b|\bautomatic(?:ally)?\b"
    r"|reloads? by itself|\benable javascript\b|\bwhile we (?:check|verify)\b",
    re.I,
)
# A form that stands before the whole site says what it is for; a check beside a contact form
# only shows its box.
_TICK = re.compile(r"\b(?:tick|check|click)(?: on)? the (?:check)?box\b", re.I)
_GUARD = re.compile(r"\bprevent (?:automated|spam)|\bautomated (?:spam|bots?|requests)\b", re.I)
# A script or reload that belongs to a check: a path that names one, or a meta refresh.
_CHECK_MECHANISM = re.compile(
    r"challenge|proof-?of-?work|\bpow[-_.]|/captcha|\brefresh\s+\d+\s*;\s*url=", re.I
)


def _first_part(title: str) -> str:
    return re.split(r"\s+[-|\u00b7\u2022\u2013\u2014]\s+|\s*[|\u00b7\u2022\u2013\u2014]\s*", title)[
        0
    ]


def _product(dom: str, headers: Mapping[str, str]) -> str | None:
    for name, markers in PRODUCTS:
        if any(marker in dom for marker in markers):
            return name
    for header, value, name in _PRODUCT_HEADERS:
        if headers.get(header, "").lower() == value:
            return name
    return None


def _says_check(heading: str, content: str) -> bool:
    first = next((line for line in content.splitlines() if line.strip()), "")
    names = (_first_part(heading.strip()), first.strip().lstrip("# "))
    return any(_CHECK_SENTENCE.fullmatch(name) for name in names)


def _asks_for_a_tick(text: str) -> bool:
    """A forum put the check under its own name, as the page of every address (2026-12-26)."""
    return bool("human verification" in text and _TICK.search(text) and _GUARD.search(text))


def _waits(text: str, dom: str, headers: Mapping[str, str]) -> bool:
    return bool(_WAITING.search(text) or _CHECK_MECHANISM.search(dom) or "refresh" in headers)


def check_page(
    *,
    heading: str,
    text: str,
    dom: str,
    content: str,
    units: int,
    headers: Mapping[str, str],
) -> str | None:
    """Evidence that the page is a check and nothing else, or None.

    `heading`, `text` and `dom` are lower-cased; `units` counts the visible words.
    """
    product = _product(dom, headers)
    # Product markup plus the product's wording on a short page. The wording keeps a short
    # real page that still carries a leftover script id from being called a check.
    if (
        product
        and units < SHORT_UNITS
        and (_POW_TEXT.search(heading) or _POW_TEXT.search(text) or "challenge" in heading)
    ):
        return f"{product} proof-of-work check page with withheld content"
    if units < HOLDING_UNITS and _says_check(heading, content) and _waits(text, dom, headers):
        # A product we do not know: a check sentence as the title or first heading, almost
        # no other text, and a wait, a reload or a challenge script. The sentence alone is
        # not enough: a short essay can have that title.
        return "Visitor-check page with withheld content"
    if units < HOLDING_UNITS and "captcha" in dom and _asks_for_a_tick(text):
        return "Human verification challenge with withheld content"
    return None
