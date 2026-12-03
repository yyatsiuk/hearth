"""Reuse exact vehicle evidence when pricing the same VIN."""

from hearth.offers.cars.analysis.evidence import exact_miles, label, model_year, sale_state
from hearth.offers.cars.analysis.fair_subject import subject_amount
from hearth.offers.cars.contracts import Row
from hearth.offers.cars.history.observations import Observation
from hearth.offers.cars.official.common import claim


def history_subject(
    identity: Row | None, vehicles: tuple[Row, ...], entries: tuple[Observation, ...]
) -> Row | None:
    if identity is None:
        return None
    active = tuple(row for row in vehicles if row.kind == "listing" and sale_state(row) == "active")
    web = tuple(
        _listing(e)
        for e in entries
        if e.live_listing
        and e.model_year == model_year(identity)
        and (not e.make or e.make.casefold() == label(identity, "make"))
        and (not e.model or e.model.casefold() == label(identity, "model"))
    )
    listing = max(
        (*active, *web),
        key=lambda row: (exact_miles(row) is not None, subject_amount(row) is not None),
        default=None,
    )
    base = (listing or identity).model_copy(update={"kind": "listing"})
    fields = {c.field for c in base.claims}
    extra = tuple(c for c in identity.claims if c.field not in fields)
    return base.model_copy(update={"claims": (*base.claims, *extra)})


def _listing(entry: Observation) -> Row:
    ref = entry.ref
    fields = [claim(ref, "listing_url", ref.url), claim(ref, "sale_state", "active")]
    if entry.miles is not None and entry.exact_mileage:
        fields.append(claim(ref, "miles", entry.miles, "mi"))
    if entry.price_kind == "ask" and entry.price is not None:
        fields.append(claim(ref, "ask_usd", entry.price, "USD"))
    if entry.location:
        fields.append(claim(ref, "location", entry.location))
    if entry.trim:
        fields.append(claim(ref, "trim", entry.trim))
    return Row(key=ref.url, kind="listing", refs=(ref,), claims=tuple(fields))
