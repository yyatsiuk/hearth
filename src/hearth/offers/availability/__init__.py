"""Read whole, request-matched public travel offers."""

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from hearth.offers.availability.query import Lookup
    from hearth.offers.availability.reader import read_lookup, render_lookup
    from hearth.offers.availability.types import CarClass, Kind, Order

__all__ = ["CarClass", "Kind", "Lookup", "Order", "read_lookup", "render_lookup"]


def __getattr__(name: str) -> Any:
    if name == "CarClass":
        from hearth.offers.availability.types import CarClass  # noqa: PLC0415

        return CarClass
    if name == "Kind":
        from hearth.offers.availability.types import Kind  # noqa: PLC0415

        return Kind
    if name == "Lookup":
        from hearth.offers.availability.query import Lookup  # noqa: PLC0415

        return Lookup
    if name == "Order":
        from hearth.offers.availability.types import Order  # noqa: PLC0415

        return Order
    if name == "read_lookup":
        from hearth.offers.availability.reader import read_lookup  # noqa: PLC0415

        return read_lookup
    if name == "render_lookup":
        from hearth.offers.availability.reader import render_lookup  # noqa: PLC0415

        return render_lookup
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
