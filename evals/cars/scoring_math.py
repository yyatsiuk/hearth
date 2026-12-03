"""Independently check the calculation and every operand reference."""

from decimal import ROUND_HALF_UP, Decimal
from statistics import median, quantiles

from hearth.offers.cars.contracts import CarQuery, Claim, Report, Row
from hearth.offers.cars.vin import join_vin


def claims(row: Row, name: str) -> tuple[Claim, ...]:
    return tuple(c for c in row.claims if c.field == name)


def norm(value: object) -> str:
    return " ".join(str(value).casefold().split())


def values(row: Row, name: str) -> set[str]:
    return {norm(c.value) for c in claims(row, name)}


def numbers(row: Row, name: str) -> tuple[Decimal, ...]:
    return tuple(Decimal(c.value) for c in claims(row, name) if type(c.value) in (int, Decimal))


def _operand_refs(claim: Claim, operands: tuple[Claim, ...]) -> bool:
    return all(set(operand.refs) <= set(claim.refs) for operand in operands)


def median_arithmetic(q: CarQuery, report: Report) -> bool:
    for row in report.rows:
        for result in claims(row, "sample_median_usd"):
            operands = _sample_operands(q, report, row, result)
            unique_keys = {key for key, _ in operands}
            threshold = 5 if q.effective_topic == "fair" else 3
            if (
                len(unique_keys) != len(operands)
                or len(operands) < threshold
                or not _operand_refs(result, tuple(c for _, c in operands))
            ):
                return False
            prices = tuple(Decimal(c.value) for _, c in operands)
            if result.value != median(prices):
                return False
            if q.effective_topic == "fair" and not _fair_math(row, result, prices):
                return False
    return True


def _fair_math(row: Row, result: Claim, prices: tuple[Decimal, ...]) -> bool:
    middle = Decimal(result.value)
    subject = (*claims(row, "ask_usd"), *claims(row, "sold_price_usd"))
    deltas = (*claims(row, "difference_usd"), *claims(row, "difference_pct"))
    if len({c.value for c in subject}) != 1 or len(deltas) != 2 or middle <= 0:
        return False
    value = Decimal(subject[0].value)
    difference = value - middle
    pct = (100 * difference / middle).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    held_out = tuple(
        amount / median(prices[:i] + prices[i + 1 :]) - 1 for i, amount in enumerate(prices)
    )
    q1, _, q3 = quantiles(held_out, method="inclusive")
    residual = difference / middle
    verdict = "within the typical range"
    if residual < q1:
        verdict = "below the typical range"
    if residual > q3:
        verdict = "above the typical range"
    error = (100 * median(abs(e) for e in held_out)).quantize(
        Decimal("0.1"), rounding=ROUND_HALF_UP
    )
    return (
        numbers(row, "unique_vehicles") == (Decimal(len(prices)),)
        and numbers(row, "sample_min_usd") == (min(prices),)
        and numbers(row, "sample_max_usd") == (max(prices),)
        and numbers(row, "difference_usd") == (difference,)
        and numbers(row, "difference_pct") == (pct,)
        and values(row, "verdict") == {verdict}
        and numbers(row, "market_typical_error_pct") == (error,)
        and all(_operand_refs(delta, (*subject, result)) for delta in deltas)
    )


def _sample_operands(
    q: CarQuery, report: Report, row: Row, result: Claim
) -> tuple[tuple[str, Claim], ...]:
    inputs: list[tuple[str, Claim]] = []
    for candidate in report.rows:
        vins = values(candidate, "vin")
        if len(vins) != 1 or (vin := join_vin(next(iter(vins)))) is None:
            continue
        if q.effective_topic == "fair":
            if candidate.key == row.key:
                continue
            options = (*claims(candidate, "ask_usd"), *claims(candidate, "sold_price_usd"))
        else:
            options = claims(candidate, "comparable_price_usd")
        bound = tuple(
            c
            for c in options
            if type(c.value) in {int, Decimal} and set(c.refs) <= set(result.refs)
        )
        if bound and len({c.value for c in bound}) == 1:
            inputs.append((vin, bound[0]))
    return tuple(inputs)


def _msrp_math(report: Report) -> bool:
    quotes = tuple((stock, c) for stock in report.rows for c in claims(stock, "msrp_usd"))
    for row in report.rows:
        if not claims(row, "msrp_usd"):
            continue
        for delta in claims(row, "difference_usd"):
            evidence = set(delta.refs)
            operands = tuple((stock, c) for stock, c in quotes if set(c.refs) <= evidence)
            if len(operands) != 2 or len({stock.key for stock, _ in operands}) != 2:
                return False
            low, high = sorted(Decimal(c.value) for _, c in operands)
            if delta.value != high - low:
                return False
    return True


def money_math(report: Report) -> bool:
    for row in report.rows:
        guesses = (
            ("drop_usd", "prior_ask_usd", "ask_usd"),
            ("difference_usd", "selling_usd", "ask_usd"),
        )
        for result, left, right in guesses:
            lhs, rhs = claims(row, left), claims(row, right)
            if len(lhs) == len(rhs) == 1:
                for diff in claims(row, result):
                    if result == "difference_usd" and claims(row, "sample_median_usd"):
                        continue  # The fair-price delta is checked against its own operands.
                    if not _operand_refs(diff, (*lhs, *rhs)):
                        return False
                    if Decimal(lhs[0].value) - Decimal(rhs[0].value) != diff.value:
                        return False
        if claims(row, "five_year_total_usd"):
            components = tuple(
                n
                for field in ("depreciation", "insurance", "interest", "fuel", "maintenance")
                for n in numbers(row, f"{field}_usd")
            )
            if len(components) == 5 and numbers(row, "five_year_total_usd") != (sum(components),):
                return False
    return _msrp_math(report)
