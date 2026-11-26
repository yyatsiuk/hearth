"""Public marketplace providers in registry order."""

from hearth.cars.contracts import Provider
from hearth.cars.marketplaces.provider import InventoryProvider

PROVIDERS: tuple[Provider, ...] = tuple(
    InventoryProvider(key)
    for key in (
        "autotempest",
        "autolist",
        "autotrader",
        "truecar",
        "cargurus",
        "cars_com",
        "iseecars",
        "carsforsale",
    )
)
