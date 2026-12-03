"""Carvana's public search-share envelope. Accept only vehicle and numeric filter fields."""

import base64
import binascii
import json
import re
from urllib.parse import parse_qsl, urlencode

from hearth.offers.cars.contracts import CarQuery

_RANGE_FIELDS = ("year", "price", "mileage")
_LABEL = re.compile(r"[A-Za-z0-9]+(?:[ -][A-Za-z0-9]+)*")


def filtered_path(make: str, model: str, q: CarQuery) -> str:
    selectors: dict[str, object] = {"makes": [{"name": make, "parentModels": [{"name": model}]}]}
    for key, pair in zip(_RANGE_FIELDS, (q.years, q.price_usd, q.miles), strict=True):
        if pair:
            selectors[key] = {
                k: v for k, v in zip(("min", "max"), pair, strict=True) if v is not None
            }
    payload = json.dumps({"filters": selectors}, separators=(",", ":")).encode("ascii")
    return "/cars/filters?" + urlencode({"cvnaid": base64.b64encode(payload).decode("ascii")})


def _well_formed_range(bounds: object) -> bool:
    if not isinstance(bounds, dict) or not bounds or bounds.keys() - {"min", "max"}:
        return False
    return all(type(v) is int and 0 <= v <= 999999999 for v in bounds.values()) and (
        bounds.get("min", 0) <= bounds.get("max", 999999999)
    )


def _unique(items: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("duplicate filter")
    return result


def filtered_vehicle(query: str) -> tuple[str, str] | None:
    try:
        pairs = parse_qsl(query, keep_blank_values=True, max_num_fields=1, strict_parsing=True)
        if len(pairs) != 1 or pairs[0][0] != "cvnaid":
            return None
        token = pairs[0][1]
        data: object = json.loads(
            base64.b64decode(token + "=" * (-len(token) % 4), validate=True),
            object_pairs_hook=_unique,
        )
    except (ValueError, binascii.Error, RecursionError):
        return None
    match data:
        case {
            "filters": {
                "makes": [
                    {
                        "name": str(make),
                        "parentModels": [{"name": str(model), **extra_model}],
                        **extra_make,
                    }
                ],
                **bounds,
            },
            **extra,
        }:
            if (
                extra
                or extra_model
                or extra_make
                or bounds.keys() - set(_RANGE_FIELDS)
                or not all(_well_formed_range(value) for value in bounds.values())
                or not all(len(label) <= 80 and _LABEL.fullmatch(label) for label in (make, model))
            ):
                return None
            return make, model
        case _:
            return None
