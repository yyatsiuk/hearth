"""Public availability arguments shared by the CLI and the installed reader."""

from typing import Annotated, Literal

from pydantic import BeforeValidator

Kind = Literal["flight", "hotel", "rental", "car", "calendar", "train"]
CarClass = Literal["economy", "compact", "midsize", "intermediate", "full-size", "suv", "minivan"]
CarClassInput = Annotated[
    CarClass, BeforeValidator(lambda value: value.casefold() if isinstance(value, str) else value)
]
Order = Literal["price", "site"]

KIND_HELP = (
    "flight finds dated fares and calendar finds the cheapest day. "
    "hotel finds rooms, rental finds entire vacation homes, and car finds airport rental cars. "
    "train covers direct London-Paris trips either way, one adult, one way."
)
