"""Identify delivered offers before any physical-location checks or cross-source joins."""

from hearth.offers.cars.analysis.evidence import claims, labels
from hearth.offers.cars.contracts import CarQuery, Claim, Row


def delivery_offer(q: CarQuery, row: Row, platform: str) -> Row:
    if "pickup only" in labels(row, "fulfillment"):
        return row
    # Carvana sells for delivery. CarMax also ships between its own stores;
    # only explicit home delivery to the shopper's ZIP qualifies a CarMax offer.
    destinations = claims(row, "shipping_destination")
    home = tuple(c for c in destinations if c.qualifier == "home delivery to")
    if platform == "carvana":
        refs = row.refs
        qualifier = "retailer delivery"
    elif platform == "carmax" and home and (not q.zip or {c.value for c in home} == {q.zip}):
        refs = tuple(dict.fromkeys(ref for c in home for ref in c.refs))
        qualifier = "card offers home delivery"
    else:
        return row
    fulfillment = Claim(
        field="fulfillment", value="delivered", qualifier=qualifier, unit=None, refs=refs
    )
    fees = tuple(
        c
        for c in claims(row, "shipping_usd")
        if "transfer" not in (label := (c.qualifier or "").casefold())
        and (platform == "carvana" or "delivery" in label)
    )
    # A card can quote another destination; retain its original quote but do not
    # describe that amount as the fee for delivery to this shopper.
    matched = not q.zip or not destinations or {c.value for c in destinations} == {q.zip}
    fee = (
        (fees[0].model_copy(update={"field": "delivery_fee_usd"}),)
        if matched and len({c.value for c in fees}) == 1
        else ()
    )
    return row.model_copy(update={"claims": (*row.claims, fulfillment, *fee)})
