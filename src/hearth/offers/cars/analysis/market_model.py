"""Robust log-ask estimates and leave-one-out calibration for one vehicle model."""

from collections import Counter
from dataclasses import dataclass
from math import exp, isfinite, log
from statistics import median, quantiles

MIN_CARS = 25
MIX_NOTE = "priced at the sample's mix of trims"
MIN_MILEAGE_SPAN = 20_000
_MIN_TRIM_CARS = 5
_ITERATIONS = 25


def trim_word(trim: str | None) -> str | None:
    if trim is None or " ".join(trim.casefold().split()) in {
        "",
        "?",
        "unknown",
        "not stated",
        "unspecified",
        "unverified",
        "n/a",
    }:
        return None
    return trim.split()[0].casefold()


@dataclass(frozen=True, slots=True)
class MarketPoint:
    """One distinct car with an exact odometer and a positive asking price."""

    year: int
    miles: int
    trim: str | None
    ask: float


@dataclass(frozen=True, slots=True)
class Residuals:
    """Fractional errors relative to the held-out prediction."""

    values: tuple[float, ...]

    @property
    def typical_error(self) -> float:
        return median(abs(value) for value in self.values)

    @property
    def middle_half(self) -> tuple[float, float]:
        lower, _, upper = quantiles(self.values, method="inclusive")
        return lower, upper

    def position(self, residual: float) -> str:
        lower, upper = self.middle_half
        if residual < lower:
            return "below the typical range"
        if residual > upper:
            return "above the typical range"
        return "within the typical range"

    def share_above(self, residual: float) -> float:
        return sum(value > residual for value in self.values) / len(self.values)


@dataclass(frozen=True, slots=True)
class Estimate:
    expected: float
    unapplied: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _Coefficients:
    intercept: float
    mileage: float
    age: float
    trims: tuple[tuple[str, float], ...]
    # The share-weighted mean trim effect over every car in the sample: the level of an
    # unknown or rare trim. Cars of rare or unknown trims count with the reference's 0.
    mix: float = 0.0

    def effect(self, trim: str | None) -> float:
        return next((value for name, value in self.trims if name == trim), self.mix)

    def expected(self, mile_units: float, age: int, trim: str | None) -> float:
        return exp(self.intercept + self.mileage * mile_units + self.age * age + self.effect(trim))


@dataclass(frozen=True, slots=True)
class MarketModel:
    coefficients: _Coefficients
    year_bounds: tuple[int, int]
    mileage_bounds: tuple[int, int]
    reference_year: int
    reference_miles: float
    residuals: Residuals

    @property
    def sample_size(self) -> int:
        return len(self.residuals.values)

    def estimate(self, year: int | None, miles: int | None, trim: str | None) -> Estimate:
        """Use the nearest supported boundary or the sample center for a missing input."""
        unapplied: list[str] = []
        used_year = (
            min(max(year, self.year_bounds[0]), self.year_bounds[1])
            if year is not None
            else self.reference_year
        )
        used_miles = (
            min(max(miles, self.mileage_bounds[0]), self.mileage_bounds[1])
            if miles is not None
            else self.reference_miles
        )
        word = trim_word(trim)
        if miles is None:
            unapplied.append("mileage adjustment not applied (exact mileage unavailable)")
        elif miles != used_miles:
            unapplied.append("mileage adjustment beyond the sample not applied")
        if year is None:
            unapplied.append("model-year adjustment not applied (year unknown)")
        elif year != used_year:
            unapplied.append("model-year adjustment beyond the sample not applied")
        if word is None:
            unapplied.append(f"trim unknown, {MIX_NOTE}")
        elif all(name != word for name, _ in self.coefficients.trims):
            unapplied.append(f"fewer than five cars with that trim, {MIX_NOTE}")
        expected = self.coefficients.expected(
            (used_miles - self.reference_miles) / 10000, self.reference_year - used_year, word
        )
        return Estimate(expected, tuple(unapplied))


@dataclass(frozen=True, slots=True)
class DepreciationProjection:
    expected_now: float
    expected_future: float
    sample_size: int
    typical_error: float
    unapplied: tuple[str, ...]


def project_depreciation(
    model: MarketModel, year: int, miles: int, trim: str | None, *, years: int, miles_per_year: int
) -> DepreciationProjection | None:
    """Return modeled asks in USD, with fractional typical error, inside both observed bounds."""
    future_year = year - years
    future_miles = miles + years * miles_per_year
    low_year, high_year = model.year_bounds
    low_miles, high_miles = model.mileage_bounds
    if not (
        years >= 0
        and miles_per_year >= 0
        and low_year <= future_year <= year <= high_year
        and low_miles <= miles <= future_miles <= high_miles
    ):
        return None
    now = model.estimate(year, miles, trim)
    future = model.estimate(future_year, future_miles, trim)
    return DepreciationProjection(
        now.expected,
        future.expected,
        model.sample_size,
        model.residuals.typical_error,
        now.unapplied,
    )


@dataclass(frozen=True, slots=True)
class _Observation:
    miles: float
    age: int
    trim: str | None
    log_ask: float


@dataclass(frozen=True, slots=True)
class _DesignRow:
    entries: tuple[tuple[int, float], ...]
    products: tuple[tuple[int, int, float], ...]
    target: float


def _solve(matrix: list[list[float]]) -> list[float] | None:
    """Solve an augmented symmetric system by Gaussian elimination with pivoting."""
    size = len(matrix)
    threshold = 1e-12 * max(row[i] for i, row in enumerate(matrix))
    for col in range(size):
        pivot = max(range(col, size), key=lambda i: abs(matrix[i][col]))
        matrix[col], matrix[pivot] = matrix[pivot], matrix[col]
        row = matrix[col]
        if abs(row[col]) <= threshold:
            return None
        for lower in matrix[col + 1 :]:
            ratio = lower[col] / row[col]
            for j in range(col + 1, size + 1):
                lower[j] -= ratio * row[j]
    solution = [0.0] * size
    for i in reversed(range(size)):
        row = matrix[i]
        solution[i] = (row[-1] - sum(row[j] * solution[j] for j in range(i + 1, size))) / row[i]
    return solution


def _weighted_fit(
    design: tuple[_DesignRow, ...], weights: list[float], size: int
) -> list[float] | None:
    matrix = [[0.0] * (size + 1) for _ in range(size)]
    for point, weight in zip(design, weights, strict=True):
        for i, j, value in point.products:
            matrix[i][j] += weight * value
        target = weight * point.target
        for i, value in point.entries:
            matrix[i][-1] += value * target
    for i, row in enumerate(matrix):
        for j in range(i):
            matrix[j][i] = row[j]
    return _solve(matrix)


def _design_row(point: _Observation, trim_columns: dict[str, int]) -> _DesignRow:
    entries: tuple[tuple[int, float], ...] = ((0, 1.0), (1, point.miles), (2, float(point.age)))
    if point.trim is not None and point.trim in trim_columns:
        entries = (*entries, (trim_columns[point.trim], 1.0))
    products = tuple((i, j, x * y) for i, x in entries for j, y in entries if j <= i)
    return _DesignRow(entries, products, point.log_ask)


def _huber(design: tuple[_DesignRow, ...], size: int) -> list[float] | None:
    weights = [1.0] * len(design)
    previous: list[float] | None = None
    for _ in range(_ITERATIONS):
        coefficients = _weighted_fit(design, weights, size)
        if coefficients is None:
            return None
        if previous and max(abs(a - b) for a, b in zip(previous, coefficients, strict=True)) < 1e-9:
            return coefficients
        residuals = [
            row.target - sum(coefficients[i] * x for i, x in row.entries) for row in design
        ]
        center = median(residuals)
        scale = median(abs(value - center) for value in residuals) / 0.6745
        cutoff = 1.345 * max(scale, 1e-9)
        weights = [min(1.0, cutoff / max(abs(value), 1e-12)) for value in residuals]
        previous = coefficients
    return previous


def _fit(data: tuple[_Observation, ...]) -> _Coefficients | None:
    counts = Counter(point.trim for point in data)
    # The reference is the commonest qualifying trim (ties by name). It used to be the first
    # in price order, so one cheap car's trim moved an unknown-trim price by 17% (2022 Model
    # 3, 2026-11-26). Rare and unknown trims share the reference's column in the fit.
    common = tuple(
        sorted(
            (trim for trim, n in counts.items() if trim is not None and n >= _MIN_TRIM_CARS),
            key=lambda trim: (-counts[trim], trim),
        )
    )
    effects = common[1:]
    columns = {trim: i for i, trim in enumerate(effects, start=3)}
    design = tuple(_design_row(point, columns) for point in data)
    coefficients = _huber(design, 3 + len(effects))
    if coefficients is None:
        return None
    fitted = tuple(
        (trim, coefficients[columns[trim]] if trim in columns else 0.0) for trim in common
    )
    mix = sum(counts[trim] * value for trim, value in fitted) / len(data)
    return _Coefficients(coefficients[0], coefficients[1], coefficients[2], fitted, mix)


def _leave_one_out(data: tuple[_Observation, ...]) -> Residuals | None:
    residuals = []
    for index, held_out in enumerate(data):
        fitted = _fit(data[:index] + data[index + 1 :])
        if fitted is None:
            return None
        expected_log = (
            fitted.intercept
            + fitted.mileage * held_out.miles
            + fitted.age * held_out.age
            + fitted.effect(held_out.trim)
        )
        log_ratio = held_out.log_ask - expected_log
        if not isfinite(log_ratio) or abs(log_ratio) > 700:
            return None
        residuals.append(exp(log_ratio) - 1)
    return Residuals(tuple(residuals))


def fit_market_model(points: tuple[MarketPoint, ...]) -> MarketModel | None:
    """Fit already-distinct cars of one make and model, or abstain if calibration fails."""
    if len(points) < MIN_CARS or any(not isfinite(p.ask) or p.ask <= 0 for p in points):
        return None
    low_miles, high_miles = min(p.miles for p in points), max(p.miles for p in points)
    if high_miles - low_miles < MIN_MILEAGE_SPAN:
        return None
    low_year, high_year = min(p.year for p in points), max(p.year for p in points)
    reference_year = int(median(p.year for p in points))
    reference_miles = median(p.miles for p in points)
    # One fixed order keeps the fit identical across fair, compare and listing searches.
    ordered = sorted(points, key=lambda p: (p.ask, p.year, p.miles, trim_word(p.trim) or ""))
    data = tuple(
        _Observation(
            (p.miles - reference_miles) / 10000,
            reference_year - p.year,
            trim_word(p.trim),
            log(p.ask),
        )
        for p in ordered
    )
    coefficients = _fit(data)
    if coefficients is None or (residuals := _leave_one_out(data)) is None:
        return None
    return MarketModel(
        coefficients,
        (low_year, high_year),
        (low_miles, high_miles),
        reference_year,
        reference_miles,
        residuals,
    )
