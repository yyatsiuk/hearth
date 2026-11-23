"""Public availability arguments shared by the CLI and the installed reader."""

from typing import Literal

Kind = Literal["flight", "hotel", "rental", "car", "calendar", "train"]
CarClass = Literal["suv"]
Order = Literal["price", "site"]
