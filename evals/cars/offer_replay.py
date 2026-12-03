"""Run exact legacy panel selectors through their public offers equivalents."""

from hearth.daemon.offer_car_plan import Part, plan
from hearth.offers.cars.contracts import CarQuery

# The public median now uses car_sale listings. The dated median and depreciation
# cases grade a different report and stay on their exact legacy selectors.
_MODEL_VALUES = {"guide", "msrp", "incentives"}


def _public_kind(q: CarQuery) -> tuple[str, str | None] | None:
    if q.kind == "listings":
        return "car_sale", None
    if q.kind == "compare" and q.urls and not q.vin:
        return "car_compare", None
    if q.kind == "facts" and q.topic == "decode" and q.vin and not q.urls:
        return "car_check", "specs"
    if (
        q.kind == "value"
        and q.topic == "fair"
        and bool(q.vin) != bool(q.urls)
        and (not q.urls or len(q.urls) == 1)
    ):
        return "car_check", "price"
    if (
        q.make
        and q.model
        and not q.vin
        and q.topic is not None
        and (
            (q.kind == "facts" and q.topic != "decode")
            or (q.kind == "value" and q.topic in _MODEL_VALUES)
        )
    ):
        return "car_model", "value" if q.topic == "guide" else q.topic
    return None


def offer_part(q: CarQuery) -> tuple[str, Part] | None:
    if (public := _public_kind(q)) is None:
        return None
    kind, topic = public
    fields = q.model_dump(exclude_none=True)
    fields.update(kind=kind, topic=topic, destination=fields.pop("zip", None))
    low, high = fields.pop("price_usd", (None, None))
    parts = plan({**fields, "min_price": low, "max_price": high})
    for part in parts:
        if part.query == q and not part.resolve_listing:
            return kind, part
    return None
