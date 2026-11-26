"""Lithia and AutoNation public inventory."""

from hearth.cars.contracts import Provider
from hearth.cars.dealers.prices import dealer_prices
from hearth.cars.dealers.provider import RetailProvider

PROVIDERS: tuple[Provider, ...] = (
    RetailProvider("lithia", dealer_prices),
    RetailProvider("autonation", dealer_prices),
)
