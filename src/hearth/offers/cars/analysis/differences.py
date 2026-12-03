"""Arithmetic on prices that have the same source-defined comparison basis."""

from collections import defaultdict
from decimal import Decimal

from hearth.offers.cars.contracts import Claim, Ref, Row

from .evidence import claims, label, number, sourced


def _operands(*inputs: Claim) -> tuple[Ref, ...]:
    return tuple(dict.fromkeys(ref for c in inputs for ref in c.refs))


def _paired_prices(row: Row, first: str, second: str) -> tuple[Claim, Claim] | None:
    current, previous = claims(row, first), claims(row, second)
    if len(current) != 1 or len(previous) != 1:
        return None
    left, right = current[0], previous[0]
    # Two prices from one dated listing are linkable even if field locators differ.
    if not {(r.source, r.url, r.read_at) for r in left.refs}.intersection(
        (r.source, r.url, r.read_at) for r in right.refs
    ):
        return None
    return left, right


def annotate_price(row: Row) -> Row:
    added: list[Claim] = []
    if not claims(row, "drop_usd") and (pair := _paired_prices(row, "prior_ask_usd", "ask_usd")):
        prior, current = (number(c, "USD") for c in pair)
        if prior is not None and current is not None and prior > current >= 0:
            added.append(sourced("drop_usd", prior - current, _operands(*pair), "USD"))
    if not claims(row, "difference_usd") and (
        pair := _paired_prices(row, "selling_usd", "ask_usd")
    ):
        selling, ask = (number(c, "USD") for c in pair)
        if selling is not None and ask is not None:
            added.append(
                sourced(
                    "difference_usd",
                    selling - ask,
                    _operands(*pair),
                    "USD",
                    "Published selling price minus advertised ask",
                )
            )
    return row.model_copy(update={"claims": (*row.claims, *added)}) if added else row


def compare_msrp(rows: tuple[Row, ...]) -> tuple[Row, ...]:
    """Show a documented trim span within each publisher's MSRP table."""
    groups: dict[tuple[object, ...], list[tuple[Decimal, int, Claim]]] = defaultdict(list)
    for index, row in enumerate(rows):
        offers = claims(row, "msrp_usd")
        if len(offers) != 1 or not label(row, "trim"):
            continue
        offer = offers[0]
        ref = offer.refs[0]
        if (price := number(offer, "USD")) is not None:
            key = (
                ref.source,
                ref.url,
                ref.read_at,
                label(row, "make"),
                label(row, "model"),
                tuple(c.value for c in claims(row, "year")),
                offer.qualifier,
            )
            groups[key].append((price, index, offer))
    result = list(rows)
    for offers_within_basis in groups.values():
        if len(offers_within_basis) < 2:
            continue
        low, high = min(offers_within_basis), max(offers_within_basis)
        lower_trim, higher_trim = label(rows[low[1]], "trim"), label(rows[high[1]], "trim")
        row = rows[low[1]]
        evidence = _operands(low[2], high[2], *claims(row, "trim"), *claims(rows[high[1]], "trim"))
        derived = sourced(
            "difference_usd",
            high[0] - low[0],
            evidence,
            "USD",
            f"{higher_trim} minus {lower_trim} on this MSRP table",
        )
        result[low[1]] = row.model_copy(update={"claims": (*row.claims, derived)})
    return tuple(result)
