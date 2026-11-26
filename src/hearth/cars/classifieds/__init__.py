"""Public classifieds providers."""

from hearth.cars.contracts import Provider
from hearth.cars.marketplaces.provider import InventoryProvider

PROVIDERS: tuple[Provider, ...] = (InventoryProvider("hemmings"), InventoryProvider("craigslist"))
