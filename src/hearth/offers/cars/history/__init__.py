"""Anonymous public package menus and the DOJ's NMVTIS directory."""

from hearth.offers.cars.contracts import Provider
from hearth.offers.cars.history.menus import AUTOCHECK, CARFAX, NMVTIS

PROVIDERS: tuple[Provider, ...] = (CARFAX, AUTOCHECK, NMVTIS)
