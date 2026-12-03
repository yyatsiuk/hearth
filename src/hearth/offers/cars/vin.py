"""VIN syntax and North American identity checks."""

import re

_VIN = re.compile(r"[A-HJ-NPR-Z0-9]{17}", re.ASCII | re.IGNORECASE)
_VALUES = dict(
    zip(
        "ABCDEFGHJKLMNPRSTUVWXYZ",
        (1, 2, 3, 4, 5, 6, 7, 8, 1, 2, 3, 4, 5, 7, 9, 2, 3, 4, 5, 6, 7, 8, 9),
        strict=True,
    )
)
_WEIGHTS = (8, 7, 6, 5, 4, 3, 2, 10, 0, 9, 8, 7, 6, 5, 4, 3, 2)


def normalize_vin(raw: str) -> str | None:
    vin = raw.strip()
    # Listings sometimes replace the end of the serial number with Xs instead of asterisks.
    if _VIN.fullmatch(vin) is None or vin.upper().endswith("XXX"):
        return None
    return vin.upper()


def check_digit(vin: str) -> str:
    """Calculate position nine for a 17-character uppercase VIN token."""
    values = (int(char) if char.isdigit() else _VALUES[char] for char in vin)
    check = sum(value * weight for value, weight in zip(values, _WEIGHTS, strict=True)) % 11
    return "0123456789X"[check]


def join_vin(raw: str) -> str | None:
    vin = normalize_vin(raw)
    return vin if vin is not None and vin[8] == check_digit(vin) else None
