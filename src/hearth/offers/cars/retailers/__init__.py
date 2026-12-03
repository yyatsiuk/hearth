"""CarMax and Carvana public inventory."""

from hearth.offers.cars.contracts import Provider
from hearth.offers.cars.dealers.provider import RetailProvider
from hearth.offers.cars.retailers.prices import retail_prices

PROVIDERS: tuple[Provider, ...] = (
    RetailProvider("carmax", retail_prices),
    RetailProvider("carvana", retail_prices),
)
