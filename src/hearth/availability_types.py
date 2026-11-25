"""Public availability arguments shared by the CLI and the installed reader."""

from typing import Annotated, Literal

from pydantic import BeforeValidator

Kind = Literal["flight", "hotel", "rental", "car", "calendar", "train"]
CarClass = Literal["economy", "compact", "midsize", "intermediate", "full-size", "suv", "minivan"]
CarClassInput = Annotated[
    CarClass, BeforeValidator(lambda value: value.casefold() if isinstance(value, str) else value)
]
Order = Literal["price", "site"]
