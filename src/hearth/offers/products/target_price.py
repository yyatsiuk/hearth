"""The single online price under the selected Target item's own heading."""

import json
import re
from decimal import Decimal
from urllib.parse import parse_qs, urlsplit

from hearth.models import Document
from hearth.offers.products.text import money

# Target's selected item heading is followed by an optional ratings/questions link, the
# amount, then "When purchased online". Later amounts can be insurance or related items.
_ONLINE = re.compile(
    r"^\s*(?:\[[^\]\n]{1,80}\]\(https://[^\s)]+\)\s*){0,2}"
    r"(?:Rarely returned\s*\n\s*)?"
    r"(\$\d[\d,]*(?:\.\d{2})?)(?: reg \$[\d,]+(?:\.\d{2})?)?"
    r"(?:\s*\n\s*\$[\d,]+(?:\.\d{2})? off ends today)?\s*\n\s*When purchased online\s*(?:\n|$)",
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


def online_terms(page: Document, name: str) -> tuple[Decimal | None, str | None]:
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


def _field(data: object, *keys: str) -> object:
    for key in keys:
        if not isinstance(data, dict):
            return None
        data = data.get(key)
    return data


def store_holds(scripts: tuple[str, ...], sku: str) -> bool:
    """Target Plus partners ship their own items. A store hold is Target's own inventory."""
    holds: set[bool] = set()
    for raw in scripts:
        try:
            queries = _field(json.loads(raw), "props", "dehydratedState", "queries")
        except (ValueError, RecursionError):
            continue
        for query in queries if isinstance(queries, list) else ():
            modules = _field(query, "state", "data", "data", "data_source_modules")
            for module in modules if isinstance(modules, list) else ():
                product = _field(module, "module_data", "data", "product")
                if _field(product, "tcin") == sku:
                    active = _field(product, "item", "eligibility_rules", "hold", "is_active")
                    if isinstance(active, bool):
                        holds.add(active)
    return holds == {True}
