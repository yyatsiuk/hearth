"""Lithia and AutoNation public inventory."""

from hearth.offers.cars.contracts import Provider
from hearth.offers.cars.dealers.prices import dealer_prices
from hearth.offers.cars.dealers.provider import RetailProvider

PROVIDERS: tuple[Provider, ...] = (
    RetailProvider("lithia", dealer_prices),
    RetailProvider("autonation", dealer_prices),
)
