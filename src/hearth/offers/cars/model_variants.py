"""Everyday model names that end in a powertrain word, such as CR-V Hybrid or Bolt EV.

Publishers file most of these cars under the base model and mark the variant on the row.
Measured 2026-11-26 near Seattle: all 125 CR-V rows said model "CR-V"; the 38 hybrids among
them said so only in trim ("Hybrid EX") or fuel ("Hybrid").
"""

import re
from collections.abc import Callable, Iterable

from hearth.offers.cars.contracts import CarQuery

# Powertrain words sites keep out of the model name, longest first so "Plug-in Hybrid" wins.
VARIANTS = ("Plug-in Hybrid", "Hybrid", "PHEV", "Prime", "Electric", "EV")
# One plug-in powertrain under two names; Toyota sells its plug-ins as "Prime".
_PLUG_IN = ("Plug-in Hybrid", "PHEV")
_PLUG_IN_NAMES = (*_PLUG_IN, "Prime")
_LOWER = frozenset({"Plug-in Hybrid", "Hybrid", "Electric"})


def _words(phrase: str) -> str:
    return r"[\s-]+".join(map(re.escape, re.split(r"[\s-]+", phrase)))


_TRAILING = {p: re.compile(rf"(?<!\S){_words(p)}$", re.I) for p in VARIANTS}
_WHOLE = {p: re.compile(rf"(?<![a-z0-9]){_words(p)}(?![a-z0-9])", re.I) for p in VARIANTS}


def variant_split(label: str) -> tuple[str, str] | None:
    """Split "CR-V Hybrid" into ("CR-V", "Hybrid"); None without a phrase or a base."""
    text = " ".join(label.split())
    for phrase in VARIANTS:
        if found := _TRAILING[phrase].search(text):
            base = text[: found.start()].strip(" -")
            return (base, phrase) if base else None
    return None


def _shown(phrases: tuple[str, ...], texts: tuple[str, ...]) -> bool:
    return any(_WHOLE[p].search(text) for p in phrases for text in texts)


def shows_variant(variant: str, names: Iterable[str], fuels: Iterable[str]) -> bool:
    """Whether trim or model names show the variant; fuel counts for hybrids and Electric."""
    texts, fuel = tuple(names), tuple(fuels)
    plug_in = _shown(_PLUG_IN_NAMES, texts) or _shown(_PLUG_IN, fuel)
    if variant in _PLUG_IN:
        return plug_in
    if variant == "Hybrid":
        # The everyday "X Hybrid" is the non-plug-in car; plug-ins are sold and priced apart.
        return not plug_in and _shown(("Hybrid",), (*texts, *fuel))
    if variant == "Electric":
        return _shown(("Electric",), (*texts, *fuel))
    # EV and Prime by name only: a Bolt EUV's fuel is "Electric" too.
    return _shown((variant,), texts)


def model_fits(
    asked: str,
    models: Iterable[str],
    trims: Iterable[str],
    fuels: Iterable[str],
    *,
    key: Callable[[str], str],
) -> bool:
    """The row names the asked model, or its base model and shows the asked variant."""
    names = tuple(models)
    seen = {key(name) for name in names}
    if seen == {key(asked)}:
        return True
    split = variant_split(asked)
    return bool(
        split and seen == {key(split[0])} and shows_variant(split[1], (*trims, *names), fuels)
    )


def base_query(q: CarQuery) -> CarQuery | None:
    """The same request for the base model, when the asked model names a variant."""
    split = variant_split(q.model) if q.model else None
    return q.model_copy(update={"model": split[0]}) if split else None


def base_note(asked: str) -> str | None:
    """Words for a reply whose rows came from the base model's pages."""
    if (split := variant_split(asked)) is None:
        return None
    base, variant = split
    return f"{base} pages, {variant.lower() if variant in _LOWER else variant} rows only"


def guide_note(asked: str) -> str | None:
    """Words for a guide figure read from the base model's page."""
    if (split := variant_split(asked)) is None:
        return None
    base, variant = split
    word = variant.lower() if variant in _LOWER else variant
    return f"Base model {base}; the guide has no separate {word} page."
