"""The single online price under the selected Target item's own heading."""

import re
from decimal import Decimal
from urllib.parse import parse_qs, urlsplit

from hearth.products.contracts import ProductPage
from hearth.products.text import money

# Target's selected item heading is followed by an optional ratings/questions link, the
# amount, then "When purchased online". Later amounts can be insurance or related items.
_ONLINE = re.compile(
    r"^\s*(?:\[[^\]\n]{1,80}\]\(https://[^\s)]+\)\s*){0,2}"
    r"(\$\d[\d,]*(?:\.\d{2})?)\s*\n\s*When purchased online\s*(?:\n|$)",
    re.I,
)


def selected_id(url: str) -> str | None:
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname != "www.target.com":
        return None
    item = re.search(r"/A-(\d+)/?$", parts.path)
    if not item:
        return None
    child = parse_qs(parts.query).get("preselect", [item[1]])
    return child[0] if len(child) == 1 and child[0].isdigit() else None


def online_terms(page: ProductPage, name: str) -> tuple[Decimal | None, str | None]:
    headings = list(re.finditer(r"^# (.+)$", page.markdown, flags=re.M))
    if len(headings) != 1 or headings[0][1].strip().casefold() != name.casefold():
        return None, None
    # The next section or rule ends the item block before colour choices and add-ons.
    body = re.split(r"\n(?:#{1,6} |---)", page.markdown[headings[0].end() :], maxsplit=1)[0]
    match = _ONLINE.match(body)
    stock = re.search(
        r"^(?:currently unavailable|out of stock|in stock|sold out|discontinued)\.?[ \t]*$",
        body,
        flags=re.I | re.M,
    )
    return money(match[1]) if match else None, stock[0].strip().rstrip(".") if stock else None
