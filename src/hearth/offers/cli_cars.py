"""What --vin and --url select for each car kind, shown in that kind's own --help."""

import inspect
from collections.abc import Callable
from typing import Annotated

import typer

_ONE = "Use car_compare for two to five cars."
# One shared "Repeat for compare." sent a buyer agent to car_check with two VINs (2026-11-26).
_SELECTORS: dict[str, tuple[str, str]] = {
    "car_sale": ("Not taken: car_check takes one VIN, car_compare two to five.", ""),
    "car_check": (f"One VIN. {_ONE}", f"One listing. {_ONE}"),
    "car_compare": ("Repeat for two to five cars.", "Repeat for two to five listings."),
    "car_model": ("Not taken: use car_check for one VIN.", ""),
}


def with_selector_help[F: Callable[..., None]](kind: str, callback: F) -> F:
    """The callback with this kind's --vin and --url help; other kinds keep the shared text."""
    if kind not in _SELECTORS:
        return callback
    vin, url = _SELECTORS[kind]
    options = {
        "vin": typer.Option("--vin", help=vin),
        "urls": typer.Option("--url", help=url or "Repeat for multiple sources."),
    }
    signature = inspect.signature(callback)
    parameters = [
        p.replace(annotation=Annotated[list[str] | None, options[p.name]])
        if p.name in options
        else p
        for p in signature.parameters.values()
    ]
    callback.__signature__ = signature.replace(parameters=parameters)  # type: ignore[attr-defined]
    return callback
