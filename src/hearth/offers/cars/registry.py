"""Load only the internal car provider families, in selection order."""

from collections import Counter
from importlib import import_module
from importlib.util import find_spec
from typing import cast

from hearth.offers.cars.contracts import Provider

_FAMILIES = (
    "marketplaces",
    "marketplaces.classifieds",
    "dealers",
    "retailers",
    "enthusiast",
    "enthusiast.salvage",
    "official",
    "history",
    "guides",
    "guides.manufacturers",
)


def _load(*, require_all: bool) -> tuple[Provider, ...]:
    found: list[Provider] = []
    missing: list[str] = []
    for family in _FAMILIES:
        module = f"hearth.offers.cars.{family}"
        parent, _, name = family.rpartition(".")
        if (parent and find_spec(f"hearth.offers.cars.{parent}") is None) or find_spec(
            module
        ) is None:
            missing.append(name)
            continue
        found.extend(cast("tuple[Provider, ...]", import_module(module).PROVIDERS))
    duplicates = [key for key, count in Counter(p.key for p in found).items() if count > 1]
    if duplicates:
        raise ValueError(f"Duplicate car provider keys: {', '.join(duplicates)}")
    if missing and require_all:
        raise ValueError(f"Missing car provider families: {', '.join(missing)}")
    return tuple(found)


def providers() -> tuple[Provider, ...]:
    """Allow absent families when only a subset of provider modules is present."""
    return _load(require_all=False)


def require_providers() -> tuple[Provider, ...]:
    """Release check: every family must be installed."""
    return _load(require_all=True)
