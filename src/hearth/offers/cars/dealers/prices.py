"""Dealer selling quotes and the components of Lithia's price panel."""

import re
from decimal import Decimal
from urllib.parse import urlsplit

from hearth.offers.cars.contracts import Claim, Ref
from hearth.offers.cars.dealers.cards import Card
from hearth.offers.cars.dealers.fields import CASH, claim, labelled_amount, labelled_lines

_LABELS = (
    (
        "ask_usd",
        r"Asking Price|Advertised Price|Internet Price|Vehicle Price|Lithia Price|Our Price",
    ),
    ("selling_usd", r"(?:Total )?Selling Price|AutoNation Price"),
    ("doc_fee_usd", r"(?:Dealer )?Doc(?:umentation|umentary|ument)? Fees?"),
    ("additional_dealer_fees_usd", r"Additional (?:Dealer )?Fees?"),
    ("emissions_usd", r"Emissions(?: (?:Testing|Inspection))?(?: Charges?| Fees?)?"),
)
_COMPONENTS = ("doc_fee_usd", "additional_dealer_fees_usd", "emissions_usd")
_CARD_PRICES = re.compile(rf"{CASH}\s*{CASH}\s+Price", re.I)


def dealer_prices(card: Card, ref: Ref) -> tuple[Claim, ...]:
    if ref.source == "lithia" and urlsplit(ref.url).path == "/used-inventory/index.htm":
        pair = {
            Decimal(m[2].replace(",", ""))
            for line in card.lines
            if (m := _CARD_PRICES.fullmatch(line))
        }
        if len(pair) == 1:
            # This display appends the label "Price" to the second amount only.
            return (claim(ref, "ask_usd", pair.pop(), "USD", "Price", label="Price"),)
    fields: list[Claim] = []
    in_panel = False
    for line in labelled_lines(card.lines):
        if line.casefold() in {"price details", "pricing details", "price breakdown"}:
            in_panel = True
        for field, labels in _LABELS:
            if field in _COMPONENTS and not in_panel:
                continue
            names = labels + "|Price" if in_panel and field == "ask_usd" else labels
            if amount := labelled_amount(line, names):
                label, value = amount
                item = claim(ref, field, value, "USD", label, label=label)
                if item not in fields:
                    fields.append(item)
    # Inclusion is established only when all displayed operands reconcile to the displayed total.
    operands = {c.field: c for c in fields}
    if len(operands) == len(fields) and {"ask_usd", "selling_usd", *_COMPONENTS} <= operands.keys():
        parts = [operands[key] for key in ("ask_usd", *_COMPONENTS)]
        total = operands["selling_usd"]
        if sum(Decimal(str(c.value)) for c in parts) == total.value:
            fields.append(
                Claim(
                    field="fee_basis",
                    value=(
                        f"includes ${parts[1].value:,} documentation, "
                        f"${parts[2].value:,} additional dealer fees and "
                        f"${parts[3].value:,} emissions"
                    ),
                    unit=None,
                    qualifier="selling_usd",
                    refs=tuple(c.refs[0] for c in [*parts, total]),
                )
            )
    return tuple(fields)
