"""Match visible shipping quotes to the vehicle link in the same Carvana search tile."""

import re
from collections import defaultdict
from decimal import Decimal

from hearth.engine.snapshot.dom import text_content
from hearth.engine.snapshot.page import PageSnapshot, walk
from hearth.offers.cars.contracts import Claim, Row
from hearth.offers.cars.dealers.fields import CASH
from hearth.offers.cars.marketplaces.addresses import listing_link


def shipping_quotes(snapshot: PageSnapshot) -> dict[str, Decimal]:
    amounts: defaultdict[str, set[Decimal]] = defaultdict(set)
    for tile in walk(snapshot.root):
        if tile.attrs.get("data-testid") != "result-tile":
            continue
        urls: set[str] = set()
        fees: set[Decimal] = set()
        for node in walk(tile):
            label = node.attrs.get("data-testid")
            if label == "tile-link" and node.tag == "a":
                if link := listing_link("carvana", node.attrs.get("href", ""), snapshot.final_url):
                    urls.add(link.url)
            elif label in {"free-shipping", "shipping-cost"}:
                shown = text_content(node).strip()
                if shown.casefold() == "free shipping":
                    fees.add(Decimal(0))
                elif match := re.fullmatch(rf"{CASH} shipping", shown, re.I):
                    fees.add(Decimal(match[1].replace(",", "")))
        if len(urls) == 1:
            amounts[urls.pop()].update(fees)
    return {url: next(iter(values)) for url, values in amounts.items() if len(values) == 1}


def with_shipping(row: Row, fees: dict[str, Decimal]) -> Row:
    url = next((str(c.value) for c in row.claims if c.field == "listing_url"), "")
    if url not in fees:
        return row
    root = row.refs[0]
    ref = root.model_copy(update={"locator": f"{root.locator}; linked inventory tile shipping"})
    fee = Claim(
        field="shipping_usd", value=fees[url], unit="USD", qualifier="shipping", refs=(ref,)
    )
    return row.model_copy(update={"claims": (*row.claims, fee)})
