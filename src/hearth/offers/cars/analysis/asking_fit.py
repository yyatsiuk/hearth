"""Use the same fitted market for price judgments and listing annotations."""

from collections import defaultdict
from collections.abc import Callable
from decimal import ROUND_HALF_UP, Decimal

from hearth.offers.cars.contracts import Claim, Ref, Row

from .evidence import claims, exact_miles, label, labels, model_year, price, sourced
from .market_model import MarketModel, MarketPoint, fit_market_model
from .offer_identity import ModelKey, active_listing, model_key, row_trim
from .variant_level import level_shift, shifted_model

MARKET_CAVEAT = (
    "asking prices, not sale prices; condition, options and accident history are not in the model"
)
type PricedListing = tuple[Row, Decimal | None]


def group_ask(group: tuple[Row, ...]) -> Decimal | None:
    """Use the lowest cash offer for a car, with each offer separately attributed."""
    return min((ask for row in group if (ask := price(row)) is not None), default=None)


def market_point(row: Row, amount: Decimal | None) -> MarketPoint | None:
    year, miles = model_year(row), exact_miles(row)
    if amount is None or year is None or miles is None:
        return None
    return MarketPoint(year, miles, row_trim(row), float(amount))


def money(value: float) -> Decimal:
    return Decimal(str(value)).quantize(Decimal(1), rounding=ROUND_HALF_UP)


def percent(value: float) -> Decimal:
    return (Decimal(str(value)) * 100).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)


def accuracy(model: MarketModel) -> str:
    error = percent(model.residuals.typical_error)
    return f"typical error about {error:g}% · {model.sample_size:,} distinct cars"


def estimate_claims(
    model: MarketModel, row: Row, amount: Decimal, evidence: tuple[Ref, ...]
) -> tuple[Claim, ...]:
    estimate = model.estimate(model_year(row), exact_miles(row), row_trim(row))
    residual = float(amount) / estimate.expected - 1
    expected = money(estimate.expected)
    lower, upper = model.residuals.middle_half
    position = "rough estimate" if estimate.unapplied else model.residuals.position(residual)
    values = (
        sourced("verdict", position, evidence),
        sourced("market_position", position, evidence),
        sourced("market_expected_usd", expected, evidence, "USD"),
        sourced(
            "difference_usd",
            (amount - Decimal(str(estimate.expected))).quantize(Decimal(1), rounding=ROUND_HALF_UP),
            evidence,
            "USD",
        ),
        sourced("difference_pct", percent(residual), evidence, "percent"),
        sourced(
            "market_typical_error_pct", percent(model.residuals.typical_error), evidence, "percent"
        ),
        sourced("market_accuracy", accuracy(model), evidence),
        sourced("market_typical_low_usd", money(estimate.expected * (1 + lower)), evidence, "USD"),
        sourced("market_typical_high_usd", money(estimate.expected * (1 + upper)), evidence, "USD"),
    )
    if estimate.unapplied:
        return (*values, sourced("market_adjustments", " · ".join(estimate.unapplied), evidence))
    return (
        *values,
        sourced(
            "market_share_above_pct",
            round(100 * model.residuals.share_above(residual)),
            evidence,
            "percent",
        ),
    )


def _listing_value(
    model: MarketModel, row: Row, amount: Decimal, evidence: tuple[Ref, ...], name: str
) -> Row:
    estimate = model.estimate(model_year(row), exact_miles(row), row_trim(row))
    residual = (amount / Decimal(str(estimate.expected)) - 1) * 100
    rounded = abs(residual).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    tag = (
        f"{rounded}% {'below' if residual < 0 else 'above'} expected" if rounded else "at expected"
    )
    if len({c.value for c in claims(row, "ask_usd")}) > 1:
        tag = "best ask " + tag
    basis = tuple(dict.fromkeys((*row.refs, *evidence)))
    extra: tuple[Claim, ...] = (
        sourced("market_value_tag", tag, basis),
        sourced("market_residual_pct", residual, basis, "percent"),
        sourced("market_accuracy", f"{name} · {accuracy(model)}", evidence),
    )
    if estimate.unapplied:
        extra = (*extra, sourced("market_trim_default", True, basis))
    return row.model_copy(update={"claims": (*row.claims, *extra)})


def _listing_model_key(row: Row) -> tuple[ModelKey, bool] | None:
    if not active_listing(row) or (key := model_key(row)) is None:
        return None
    new = "new" in (labels(row, "condition") | labels(row, "market"))
    return key, new


def _variant_fit(
    model: MarketModel,
    observations: tuple[tuple[Row, MarketPoint], ...],
    shows: Callable[[Row], bool],
) -> tuple[MarketModel, str] | None:
    # A base-model sample prices a variant at the variant's own level (variant_level.py).
    level = level_shift(
        model, tuple(p for row, p in observations if shows(row)), None, own_trims=True
    )
    if level is None:
        return None
    return shifted_model(model, level), f"slope from the base model, level from {level.cars} cars"


def rate_listings(
    items: tuple[PricedListing, ...],
    training: tuple[PricedListing, ...] | None = None,
    *,
    asked: tuple[ModelKey, str] | None = None,
    variant: Callable[[Row], bool] | None = None,
) -> tuple[Row, ...]:
    """Fit one market per model; asked names the model every row was already checked against.
    With variant, the training is the base model's and the fit takes the variant's level."""

    def key_of(row: Row) -> tuple[ModelKey, bool] | None:
        found = _listing_model_key(row)
        return (asked[0], found[1]) if asked and found else found

    groups: dict[tuple[ModelKey, bool], list[PricedListing]] = defaultdict(list)
    for row, amount in items if training is None else training:
        if (key := key_of(row)) is not None:
            groups[key].append((row, amount))
    models = {}
    for key, group in groups.items():
        _, new = key
        observations = tuple((row, p) for row, amount in group if (p := market_point(row, amount)))
        if (model := fit_market_model(tuple(p for _, p in observations))) is None:
            continue
        # Cite each sample read once per tag. The full cards retain their own provenance.
        evidence = tuple(
            {
                (ref.source, ref.url, ref.read_at): ref
                for row, _ in observations
                for ref in row.refs
            }.values()
        )
        first = group[0][0]
        vehicle = asked[1] if asked else f"{label(first, 'make')} {label(first, 'model')}"
        name = f"{vehicle} ({'new' if new else 'used'})"
        if variant is not None:
            if (shifted := _variant_fit(model, observations, variant)) is None:
                continue
            model, method = shifted
            name = f"{name}, {method}"
        models[key] = (model, evidence, name)
    rated: dict[Row, Row] = {}
    for row, amount in items:
        if (key := key_of(row)) and (fit := models.get(key)):
            model, evidence, name = fit
            point = market_point(row, amount)
            if (
                amount is not None
                and point is not None
                and model.year_bounds[0] <= point.year <= model.year_bounds[1]
                and model.mileage_bounds[0] <= point.miles <= model.mileage_bounds[1]
            ):
                rated[row] = _listing_value(model, row, amount, evidence, name)
    return tuple(rated.get(row, row) for row, _ in items)
