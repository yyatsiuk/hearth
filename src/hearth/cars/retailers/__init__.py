"""CarMax and Carvana public inventory."""

from hearth.cars.contracts import Provider
from hearth.cars.dealers.provider import RetailProvider
from hearth.cars.retailers.prices import retail_prices

PROVIDERS: tuple[Provider, ...] = (
    RetailProvider("carmax", retail_prices),
    RetailProvider("carvana", retail_prices),
)
