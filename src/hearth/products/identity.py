"""Decide whether one listing is the asked product, an accessory, a bundle or another product.

Rules in order: the page's own identifiers when present, then the title, which must hold
every word of the make and model and must not be an accessory "for" that model. When in
doubt the listing is not joined.
"""

import re
from collections.abc import Callable

from hearth.products.contracts import Condition, Listing, Variant, Verdict
from hearth.products.query import ProductQuery
from hearth.products.text import compact, has_phrase, normalize, phrase_span, words

_CONNECTORS = (
    "for",
    "compatible with",
    "compatible",
    "fits",
    "fit",
    "designed for",
    "made for",
    "works with",
    "suitable for",
)
# A word that names a part or add-on rather than the product itself.
_PARTS = frozenset(
    [
        "case",
        "cover",
        "skin",
        "sleeve",
        "pouch",
        "bag",
        "earpads",
        "earpad",
        "pads",
        "pad",
        "cushion",
        "cushions",
        "tips",
        "eartips",
        "strap",
        "band",
        "hook",
        "holder",
        "mount",
        "stand",
        "protector",
        "film",
        "decal",
        "sticker",
        "cable",
        "cord",
        "charger",
        "adapter",
        "dongle",
        "battery",
        "batteries",
        "filter",
        "filters",
        "brush",
        "refill",
        "keyboard",
        "folio",
        "stylus",
        "pencil",
        "guide",
        "manual",
        "shell",
        "grips",
        "wrap",
        "headband",
        "hinge",
        "swivel",
        "assembly",
        "repair",
    ]
)
_ADD_ONS = _PARTS | frozenset(
    [
        "tag",
        "tracker",
        "speaker",
        "warranty",
        "protection",
        "care",
        "plan",
        "applecare",
        "accessory",
        "accessories",
        "kit",
        "cloth",
        "light",
        "earbuds",
        "headphones",
        "bank",
        "card",
        "software",
    ]
)
_OWN_CASE = frozenset(("charging", "magsafe", "c", "usbc", "lightning", "wireless"))
_BUNDLE = re.compile(r"\bbundle\b|\b\d+\s*items?\b|\b\d+[- ]?pack\b|\bpack of \d+\b", re.I)
_CONDITIONS: tuple[tuple[re.Pattern[str], Condition], ...] = (
    (re.compile(r"\bopen[- ]?box\b", re.I), "open box"),
    (re.compile(r"\b(?:refurbished|renewed|restored|reconditioned)\b", re.I), "refurbished"),
    (re.compile(r"\b(?:pre-?owned|used)\b", re.I), "used"),
)
_VERSIONS = frozenset(
    [
        "absolute",
        "extra",
        "plus",
        "complete",
        "origin",
        "submarine",
        "total",
        "clean",
        "animal",
        "fluffy",
        "slim",
        "motorhead",
        "pro",
        "max",
        "mini",
        "ultra",
        "lite",
        "se",
    ]
)
_COLOUR_PHRASES = (
    "platinum silver",
    "midnight blue",
    "navy blue",
    "sky blue",
    "smoky pink",
    "space gray",
    "space grey",
    "rose gold",
    "jet black",
    "midnight black",
)
_COLOURS = frozenset(
    [
        "black",
        "white",
        "silver",
        "blue",
        "gray",
        "grey",
        "pink",
        "purple",
        "green",
        "red",
        "gold",
        "yellow",
        "nickel",
        "copper",
        "sand",
        "sandstone",
        "starlight",
        "midnight",
        "beige",
        "orange",
        "brown",
        "graphite",
        "titanium",
        "iron",
        "teal",
        "champagne",
        "cream",
        "lavender",
    ]
)


def model_words(q: ProductQuery) -> tuple[str, ...]:
    """The words the title must hold: the make (if separate) and every word of the model."""
    return tuple(dict.fromkeys(q.search_text.split()))


def _span(title: tuple[str, ...], token: str) -> tuple[int, int] | None:
    if (found := phrase_span(title, token)) is not None:
        return found
    target = compact(token)
    if target.isdigit():
        # "AirPods Pro (3rd generation)" names the same model as "AirPods Pro 3".
        for i, word in enumerate(title):
            ordinal = word in {f"{target}{s}" for s in ("st", "nd", "rd", "th")}
            if ordinal and i + 1 < len(title) and title[i + 1].startswith("gen"):
                return i, i + 1
            if word in {f"{target}in", f"{target}inch"}:
                return i, i
    return None


def _model_span(q: ProductQuery, title: tuple[str, ...]) -> tuple[int, int] | str:
    """Where the last model word starts and where the model ends, or the first missing word."""
    spans = []
    for word in model_words(q):
        if (span := _span(title, word)) is None:
            return word
        spans.append(span)
    return max(s[0] for s in spans), max(s[1] for s in spans)


def _lists_models(q: ProductQuery, title: tuple[str, ...]) -> bool:
    """A title naming the model family twice is a fit list: "iPad Air 11 (M3), iPad Air (M2)"."""
    asked = [w for w in model_words(q) if not q.make or compact(w) != compact(q.make)]
    if len(asked) < 3:
        return False
    for lead in {" ".join(asked[0:2]), " ".join(asked[1:3])}:
        count, rest = 0, title
        while (span := phrase_span(rest, lead)) is not None:
            count, rest = count + 1, rest[span[1] + 1 :]
        if count >= 2:
            return True
    return False


def _before(q: ProductQuery, title: tuple[str, ...], start: int) -> bool:
    """A connector or part word before the model's last word: "Case for Sony WH-1000XM6"."""
    asked = {compact(w) for w in model_words(q)}
    lead = tuple(w for w in title[:start] if w not in asked)
    if any(re.search(rf"\b{c}\b", " ".join(lead)) for c in _CONNECTORS):
        return True
    return any(word in _PARTS for word in lead)


def _with_clause(title: tuple[str, ...], index: int) -> bool:
    return any(
        word in {"with", "w", "includes", "and"} for word in title[max(0, index - 6) : index]
    )


def _accessory(raw: str, title: tuple[str, ...], last: int) -> str | None:
    text = normalize(raw)
    spare = "replacement" in title and not _with_clause(title, title.index("replacement"))
    if spare or re.search(r"\b(?:case|left|right|earbud|charger)s? only\b", text):
        return "a replacement part"
    for index in range(last + 1, min(last + 4, len(title))):
        if title[index] in _PARTS and not _with_clause(title, index):
            return f"a part named after the model ({title[index]})"
    return None


def _named_bundle(raw: str) -> str | None:
    text = normalize(raw)
    if _BUNDLE.search(text) or re.search(r"\bkit\b", text):
        return "a bundle"
    if re.search(r"\+\s*(?!cellular|lte|5g|unlocked)[a-z0-9]", text):
        return "a bundle (+)"
    return None


def _with_bundle(title: tuple[str, ...], last: int) -> str | None:
    for index in range(last + 1, len(title)):
        word = title[index]
        if word in _ADD_ONS and _with_clause(title, index):
            if word == "case" and _OWN_CASE.intersection(title[max(0, index - 2) : index]):
                continue  # Earbuds come with their charging case ("w/ MagSafe Case").
            return f"a bundle (with {word})"
    return None


def _identifiers(q: ProductQuery, listing: Listing) -> str | None:
    """A model number the page states in its identifiers must agree with the asked one."""
    numbers = [compact(w) for w in model_words(q) if re.search(r"[a-z]", normalize(w))]
    numbers = [n for n in numbers if re.search(r"\d", n) and len(n) >= 5]
    stated = [compact(value) for kind, value in listing.ids if kind in {"mpn", "model"}]
    if not numbers or not stated:
        return None
    if any(n in s for n in numbers for s in stated):
        return None
    return "its stated model number is another product"


def classify(q: ProductQuery, listing: Listing) -> tuple[Verdict, str]:
    title = words(listing.title)
    span = _model_span(q, title)
    if isinstance(span, str):
        return "other", f"title lacks {span!r}"
    start, last = span
    cut = listing.title.rstrip().endswith(("…", "..."))
    # A named bundle that lists spare pads is still the product with extras, so the bundle
    # check comes before the part words that follow the model.
    checks: tuple[tuple[Verdict, Callable[[], str | None]], ...] = (
        (
            "accessory",
            lambda: "an accessory or part for the model" if _before(q, title, start) else None,
        ),
        ("accessory", lambda: "a list of fitting models" if _lists_models(q, title) else None),
        ("bundle", lambda: _named_bundle(listing.title)),
        ("accessory", lambda: _accessory(listing.title, title, last)),
        ("bundle", lambda: _with_bundle(title, last)),
        ("other", lambda: _identifiers(q, listing)),
        ("unconfirmed", lambda: "the title is cut short" if cut else None),
    )
    for verdict, check in checks:
        if reason := check():
            return verdict, reason
    return "match", "title holds the make and model"


def condition(listing: Listing) -> Condition | None:
    if listing.condition is not None:
        return listing.condition
    text = " ".join(filter(None, (listing.condition_text, listing.title)))
    return next((value for pattern, value in _CONDITIONS if pattern.search(text)), None)


def _colour(title: tuple[str, ...], stated: str | None, start: int) -> str | None:
    if stated:
        return " ".join(words(stated))
    for begin in (start, 0):
        if found := _colour_from(title, begin):
            return found
    return None


def _colour_from(title: tuple[str, ...], start: int) -> str | None:
    text = " ".join(title[start:])
    for phrase in _COLOUR_PHRASES:
        if re.search(rf"\b{phrase}\b", text):
            return phrase
    found = [i for i in range(start, len(title)) if title[i] in _COLOURS]
    if not found:
        return None
    run = [title[found[0]]]
    for i in range(found[0] + 1, len(title)):
        if title[i] not in _COLOURS:
            break
        run.append(title[i])  # "Yellow/Nickel" is one colourway.
    return "/".join(run)


def _version(q: ProductQuery, title: tuple[str, ...], last: int) -> str | None:
    asked = {compact(w) for w in model_words(q)}
    picked = [w for w in title[last + 1 : last + 3] if w in _VERSIONS and w not in asked]
    return " ".join(picked) or None


def variant(q: ProductQuery, listing: Listing) -> Variant:
    title = words(listing.title)
    span = _model_span(q, title)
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
    return tuple(dims)


def missing_feature(q: ProductQuery, listing: Listing, dims: Variant) -> str | None:
    """The first asked feature the offer does not show; unknown is not a match."""
    values = dict(dims)
    title = words(listing.title)
    for feature in q.features:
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
    if set(wanted.split()) <= _COLOURS | {"platinum", "space", "rose", "jet", "sky"}:
        return "colour"
    return None
