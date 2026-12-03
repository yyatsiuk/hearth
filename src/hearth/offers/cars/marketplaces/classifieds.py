"""Public classifieds providers."""

from hearth.offers.cars.contracts import Provider
from hearth.offers.cars.marketplaces.provider import InventoryProvider

PROVIDERS: tuple[Provider, ...] = (InventoryProvider("hemmings"), InventoryProvider("craigslist"))
