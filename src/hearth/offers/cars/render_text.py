"""Shared formatting for small, escaped car report fields."""

from decimal import ROUND_HALF_UP, Decimal

from hearth.engine.extract.markdown import _escape
from hearth.offers.cars.contracts import Claim

_DISPLAY = {
    "autotrader": "Autotrader",
    "truecar": "TrueCar",
    "autotempest": "AutoTempest",
    "cars_bids": "Cars & Bids",
    "cars_com": "Cars.com",
    "bat": "Bring a Trailer",
    "carmax": "CarMax",
    "carfax": "CARFAX",
    "cargurus": "CarGurus",
    "kbb": "Kelley Blue Book",
    "autocheck": "AutoCheck",
    "caredge": "CarEdge",
    "carvana": "Carvana",
    "classic": "CLASSIC.COM",
    "abetter": "A Better Bid",
}
_INITIALS = frozenset(("iaa", "iihs", "epa", "nhtsa", "nmvtis"))


def _text(value: str) -> str:
    # Fold each externally supplied value onto one escaped line, inside the page boundary.
    line = " ".join(value.split())
    return _escape("".join(char for char in line if char.isprintable()))


def _source(key: str) -> str:
    return _text(
        _DISPLAY.get(key, key.upper() if key in _INITIALS else key.replace("_", " ").title())
    )


def _dollars(field: str, value: int | Decimal, number: str) -> str:
    if field.startswith("market_") or field in {
        "difference_usd",
        "sample_median_usd",
        "sample_q1_usd",
        "sample_q3_usd",
    }:
        rounded = int(Decimal(value).quantize(Decimal(1), rounding=ROUND_HALF_UP))
        return f"${rounded:,}" if rounded >= 0 else f"-${abs(rounded):,}"
    major, dot, cents = number.lstrip("-").partition(".")
    sign = "-" if number.startswith("-") else ""
    return f"{sign}${major}{dot + cents if cents.strip('0') else ''}"


def _value(claim: Claim) -> str:
    value = claim.value
    if isinstance(value, str):
        return _text(value)
    if isinstance(value, bool):
        return "yes" if value else "no"
    if claim.field == "year":
        return str(value)
    number = format(value, ",f" if isinstance(value, Decimal) else ",d")
    if claim.unit == "USD":
        return _dollars(claim.field, value, number)
    if claim.unit == "percent":
        return f"{number}%"
    return number if claim.unit in (None, "count") else f"{number} {claim.unit}"
