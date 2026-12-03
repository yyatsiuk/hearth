"""Public US vehicle identity, safety and fuel economy providers."""

from hearth.offers.cars.contracts import Provider
from hearth.offers.cars.official.economy import EPA
from hearth.offers.cars.official.nhtsa import NHTSA
from hearth.offers.cars.official.safety import IIHS
from hearth.offers.cars.official.vpic import VPIC

PROVIDERS: tuple[Provider, ...] = (VPIC, NHTSA, EPA, IIHS)
