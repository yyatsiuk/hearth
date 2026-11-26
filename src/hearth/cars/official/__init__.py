"""Public US vehicle identity, safety and fuel economy providers."""

from hearth.cars.contracts import Provider
from hearth.cars.official.economy import EPA
from hearth.cars.official.nhtsa import NHTSA
from hearth.cars.official.safety import IIHS
from hearth.cars.official.vpic import VPIC

PROVIDERS: tuple[Provider, ...] = (VPIC, NHTSA, EPA, IIHS)
