"""Anonymous public package menus and the DOJ's NMVTIS directory."""

from hearth.cars.contracts import Provider
from hearth.cars.history.menus import AUTOCHECK, CARFAX, NMVTIS

PROVIDERS: tuple[Provider, ...] = (CARFAX, AUTOCHECK, NMVTIS)
