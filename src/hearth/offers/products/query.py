"""The product query: what the future `offers` kind `product` will pass in."""

from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, ConfigDict, Field, StrictStr, model_validator

from hearth.models import Frozen
from hearth.offers.cars.contracts import LIMIT_CAP
from hearth.tools.caller import arg

Market = Literal["new", "used"]
Sort = Literal["price"]
DEFAULT_LIMIT = 10


def _selector(value: str) -> str:
    value = " ".join(value.split())
    if not 1 <= len(value) <= 80 or not value.isprintable():
        raise ValueError("use 1 to 80 printable characters")
    return value


def _feature(value: str) -> str:
    value = " ".join(value.split())
    if not 1 <= len(value) <= 40 or not value.isprintable():
        raise ValueError("use 1 to 40 printable characters")
    return value


_Selector = Annotated[StrictStr, AfterValidator(_selector)]
_Feature = Annotated[StrictStr, AfterValidator(_feature)]
_Price = Annotated[Decimal, Field(ge=0, le=1_000_000, allow_inf_nan=False)]


class ProductQuery(Frozen):
    """One product as a person names it, with the words every offer must show."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    model: _Selector
    make: _Selector | None = None
    features: Annotated[tuple[_Feature, ...], Field(max_length=6)] = ()
    # `used` includes refurbished, renewed and open box.
    market: Market = "new"
    min_price: _Price | None = None
    max_price: _Price | None = None
    limit: Annotated[int, Field(ge=1, le=LIMIT_CAP)] = DEFAULT_LIMIT
    sort: Sort = "price"
    destination: Annotated[StrictStr, Field(pattern=r"^[0-9]{5}$")] | None = None

    @model_validator(mode="after")
    def _ordered_prices(self) -> Self:
        if (
            self.min_price is not None
            and self.max_price is not None
            and self.min_price > self.max_price
        ):
            raise ValueError(f"{arg('min_price')} must be at most {arg('max_price')}")
        return self

    @property
    def search_text(self) -> str:
        """The words typed into each store's search address: make and model only."""
        if self.make and not self.model.casefold().startswith(self.make.casefold()):
            return f"{self.make} {self.model}"
        return self.model

    @property
    def label(self) -> str:
        return " · ".join((self.search_text, *self.features))
