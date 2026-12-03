"""Cash offers, shipping, and within-card markdowns at fixed-price retailers."""

import re
from collections.abc import Iterator
from decimal import Decimal

from hearth.offers.cars.contracts import Claim, Ref
from hearth.offers.cars.dealers.cards import Card
from hearth.offers.cars.dealers.fields import CASH, claim, labelled_amount, labelled_lines, mileage

_LABELS = (
    ("ask_usd", r"(?:Current|Cash|Vehicle|Sale|Asking|CarMax|Carvana) Price|Price|Now"),
    ("prior_ask_usd", r"(?:Former|Original|Previous|Prior) Price|Was"),
    ("shipping_usd", r"Shipping(?: fee| charge)?|(?:Home )?Delivery fee|Transfer fee"),
)


def _price_lines(card: Card) -> Iterator[str]:
    for line in labelled_lines(card.lines):
        pair = re.fullmatch(
            rf"((?:Was|Now|Original price|Current price) {CASH})[,;]?\s+"
            rf"((?:Was|Now|Original price|Current price) {CASH})",
            line,
            re.I,
        )
        if pair:
            yield pair[1]
            yield pair[3]
        else:
            yield line


def retail_prices(card: Card, ref: Ref) -> tuple[Claim, ...]:
    amounts: list[Claim] = []
    for line in _price_lines(card):
        for field, labels in _LABELS:
            if amount := labelled_amount(line, labels):
                label, value = amount
                amounts.append(claim(ref, field, value, "USD", label, label=label))
        if line.lower() in {"free shipping", "free delivery", "free home delivery"}:
            amounts.append(claim(ref, "shipping_usd", 0, "USD", line))
    if not any(c.field == "ask_usd" for c in amounts):
        # A single price displayed alone in a fixed-price card is its offer. Label/value
        # pairs spanning lines (including finance or shipping) are not standalone asks.
        bare = _standalone_prices(card.lines)
        if len(bare) == 1:
            amounts.append(claim(ref, "ask_usd", bare.pop(), "USD", "displayed vehicle price"))
    amounts = list(dict.fromkeys(amounts))
    prior = [c for c in amounts if c.field == "prior_ask_usd"]
    current = [c for c in amounts if c.field == "ask_usd"]
    if ref.source == "carvana" and len(prior) == len(current) == 1:
        old, now = Decimal(str(prior[0].value)), Decimal(str(current[0].value))
        if now < old:
            amounts.append(
                Claim(
                    field="drop_usd",
                    value=old - now,
                    unit="USD",
                    qualifier="former ask minus current ask",
                    refs=(*prior[0].refs, *current[0].refs),
                )
            )
    return tuple(amounts)


def _standalone_prices(lines: tuple[str, ...]) -> set[Decimal]:
    values: set[Decimal] = set()
    for i, line in enumerate(lines):
        match = re.fullmatch(CASH + r"\*?", line)
        if not match:
            continue
        before = lines[i - 1] if i else ""
        after = lines[i + 1] if i + 1 < len(lines) else ""
        # Unlabelled dollars are usable at the head of a fixed-price card or beside its
        # odometer. A preceding label (e.g. trade-in, MSRP, taxes) owns its own amount.
        if before and not tuple(mileage((before,))):
            continue
        if (
            after
            and not re.search(r"\$\s*\d", after)
            and re.search(
                r"monthly|payment|original|previous|prior|former|\bwas\b|shipping|"
                r"fee|transfer|trade.in|msrp|lease|financ|per month|/mo",
                after,
                re.I,
            )
        ):
            continue
        values.add(Decimal(match[1].replace(",", "")))
    return values
