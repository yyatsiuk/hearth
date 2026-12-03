"""Auction inventory and individual transaction evidence from enthusiast publishers."""

from hearth.offers.cars.contracts import Provider

from ._venues import BAT, CARS_BIDS, CLASSIC

PROVIDERS: tuple[Provider, ...] = (CARS_BIDS, BAT, CLASSIC)
