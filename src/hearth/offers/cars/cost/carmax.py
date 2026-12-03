"""CarMax inventory card layout used by the cost topic."""

import re
from decimal import Decimal

from hearth.offers.cars.contracts import Claim, Ref
from hearth.offers.cars.dealers.cards import Card
from hearth.offers.cars.dealers.fields import CASH, claim, mileage
from hearth.offers.cars.dealers.provider import RetailProvider
from hearth.offers.cars.retailers.prices import retail_prices

_AVAILABILITY = re.compile(
    rf"(?:Test drive today • [\w .'-]{{1,60}}|{CASH} shipping • [A-Za-z0-9 -]{{3,25}})"
)


def _prices(card: Card, ref: Ref) -> tuple[Claim, ...]:
    ordinary = retail_prices(card, ref)
    if any(item.field == "ask_usd" for item in ordinary):
        return ordinary
    # Current inventory puts the store/shipping line and a separator between miles and ask.
    # Accept that sequence only within a bound card, never the transfer or payment amount.
    candidates = {
        Decimal(amount[1].replace(",", ""))
        for miles, availability, separator, price in zip(
            card.lines, card.lines[1:], card.lines[2:], card.lines[3:], strict=False
        )
        if tuple(mileage((miles,)))
        and _AVAILABILITY.fullmatch(availability)
        and separator == "·"
        and (amount := re.fullmatch(CASH, price))
    }
    if len(candidates) != 1:
        return ordinary
    (cash_ask,) = candidates
    evidence = claim(ref, "ask_usd", cash_ask, "USD", "displayed vehicle price")
    return (*ordinary, evidence)


CARMAX = RetailProvider("carmax", _prices)
