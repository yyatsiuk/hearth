"""Variants of one product: condition, version, colour, storage, connectivity, carrier."""

import re

from hearth.offers.products.contracts import Condition, Listing, ProductIdentity, Variant
from hearth.offers.products.identity import model_span, model_words
from hearth.offers.products.lexicon import CARRIER, COLOUR_PHRASES, COLOURS, CONDITIONS, VERSIONS
from hearth.offers.products.query import Market, ProductQuery
from hearth.offers.products.text import compact, has_phrase, normalize, words


def condition(listing: ProductIdentity) -> Condition | None:
    if listing.condition is not None and listing.condition != "new":
        return listing.condition
    text = " ".join(filter(None, (listing.condition_text, listing.title)))
    if marked := next((value for pattern, value in CONDITIONS if pattern.search(text)), None):
        return marked
    if listing.condition == "new":
        return "new"
    if listing.condition_text and re.fullmatch(
        r"(?:(?:item )?condition:\s*)?(?:brand )?new", listing.condition_text, re.I
    ):
        return "new"
    if re.search(r"\b(?:brand new|new sealed|new in box|new with tags|nwt)\b", listing.title, re.I):
        return "new"
    return None


def condition_exclusion(
    market: Market, row: Listing, *, allow_unstated: bool = False
) -> str | None:
    stated = condition(row)
    if stated is None:
        if row.condition_text:
            return "offers with an unrecognized condition"
        if row.sold_by == "store" and row.via is None:
            return None if market == "new" else "new"
        if allow_unstated:
            return None
        prefix = "marketplace " if row.sold_by == "marketplace seller" else ""
        return f"{prefix}offers with no stated condition"
    used = stated != "new"
    if used != (market == "used"):
        return "refurbished, open box or used" if used else "new"
    return None


def _colour(title: tuple[str, ...], stated: str | None, start: int) -> str | None:
    if stated:
        return " ".join(words(stated))
    for begin in (start, 0):
        if found := _colour_from(title, begin):
            return found
    return None


def _colour_from(title: tuple[str, ...], start: int) -> str | None:
    text = " ".join(title[start:])
    for phrase in COLOUR_PHRASES:
        if re.search(rf"\b{phrase}\b", text):
            return phrase
    found = [i for i in range(start, len(title)) if title[i] in COLOURS]
    if not found:
        return None
    run = [title[found[0]]]
    for i in range(found[0] + 1, len(title)):
        if title[i] not in COLOURS:
            break
        run.append(title[i])  # "Yellow/Nickel" is one colourway.
    return "/".join(run)


def _version(q: ProductQuery, title: tuple[str, ...], last: int) -> str | None:
    asked = {compact(w) for w in model_words(q)}
    picked = [w for w in title[last + 1 : last + 3] if w in VERSIONS and w not in asked]
    return " ".join(picked) or None


def variant(q: ProductQuery, listing: ProductIdentity) -> Variant:
    title = words(listing.title)
    span = model_span(q, title)
    last = span[1] if isinstance(span, tuple) else -1
    dims: list[tuple[str, str]] = []
    if version := _version(q, title, last):
        dims.append(("version", version))
    if colour := _colour(title, listing.colour, last + 1):
        dims.append(("colour", colour))
    text = " ".join(title)
    if storage := re.search(r"\b(\d+)\s?(gb|tb)\b", text):
        dims.append(("storage", f"{storage[1]}{storage[2]}".upper()))
    if {"cellular", "lte", "5g"} & set(title):
        dims.append(("connectivity", "wi-fi + cellular"))
    elif has_phrase(title, "wifi") is not None:
        dims.append(("connectivity", "wi-fi"))
    if "international" in title:
        dims.append(("region", "international model"))
    if carrier := carrier_of(listing):
        dims.append(("carrier", carrier))
    return tuple(dims)


def carrier_of(listing: ProductIdentity) -> str | None:
    """The carrier a phone is sold through, when the title names one ("Verizon iPhone 17")."""
    if re.search(r"\bunlocked\b", normalize(listing.title)):
        return None
    found = CARRIER.search(normalize(listing.title))
    return re.sub(r"\s+", "", found[1]).replace("tmobile", "t-mobile") if found else None


def missing_feature(q: ProductQuery, listing: ProductIdentity, dims: Variant) -> str | None:
    """The first asked feature the offer does not show; unknown is not a match."""
    values = dict(dims)
    title = words(listing.title)
    # A trailing colour supplied in the model is still a selector when a part number
    # establishes the base product. The store may have searched all its colours.
    model = words(q.model)
    end = len(model)
    while end > 1 and model[end - 1] in COLOURS:
        end -= 1
    inline: tuple[str, ...] = (" ".join(model[end:]),) if end < len(model) else ()
    for feature in (*q.features, *inline):
        wanted = " ".join(words(feature))
        dim = feature_dimension(feature)
        if dim == "connectivity":
            shown = values.get(dim) == ("wi-fi + cellular" if "cellular" in wanted else "wi-fi")
        elif dim == "storage":
            shown = values.get(dim) == compact(wanted).upper()
        elif dim == "colour":
            shown = set(wanted.split()) <= set(re.split(r"[ /]", values.get(dim, "")))
        else:
            shown = has_phrase(title, feature) is not None
        if not shown:
            return feature
    return None


def feature_dimension(feature: str) -> str | None:
    """The variant dimension a feature names, when it names one."""
    wanted = " ".join(words(feature))
    if wanted in {"wifi", "wi fi", "cellular", "wi fi cellular", "wifi cellular"}:
        return "connectivity"
    if re.fullmatch(r"\d+ ?(gb|tb)", wanted):
        return "storage"
    if set(wanted.split()) <= COLOURS | {"platinum", "space", "rose", "jet", "sky"}:
        return "colour"
    return None
