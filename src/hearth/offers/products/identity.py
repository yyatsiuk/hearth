"""Decide whether one listing is the asked product, an accessory, a bundle or another product.

Rules in order: a model number the asked model holds (S2725QC) identifies the item when the
title or the page's identifiers show it; otherwise the title must hold every other word of
the make and model, must not extend it with a tier word ("iPhone 17 Pro" for "iPhone 17")
and must not be an accessory "for" it. When in doubt the listing is not joined.
"""

import re
from collections.abc import Callable

from hearth.offers.products.contracts import ProductIdentity, Verdict
from hearth.offers.products.head import another_product, brandless, core_words
from hearth.offers.products.lexicon import (
    ADD_ONS,
    BUNDLE,
    CONNECTORS,
    MEASURE,
    OWN_CASE,
    PARTS,
    TIERS,
)
from hearth.offers.products.query import ProductQuery
from hearth.offers.products.text import compact, normalize, phrase_span, word_gaps, word_span, words

_UNITS = frozenset(("inch", "quart"))
Span = tuple[int, int]


def model_words(q: ProductQuery) -> tuple[str, ...]:
    """The make (if separate) and the model's words; "6 quart" or "27 inch" stays one word."""
    found: list[str] = []
    for token in normalize(q.search_text).split():
        if token in _UNITS and found and found[-1].replace(".", "").isdigit():
            found[-1] = f"{found[-1]} {token}"
        else:
            found.append(token)
    return tuple(dict.fromkeys(found))


def part_number(word: str) -> bool:
    """A maker's model number: letters and digits, long enough not to be a series name."""
    text = compact(word)
    letters, digits = sum(c.isalpha() for c in text), sum(c.isdigit() for c in text)
    return len(text) >= 6 and letters >= 2 and digits >= 2 and not MEASURE.match(text)


def _series(word: str) -> bool:
    """A short model name with a digit ("C5", "S90F", "M3") that a title can confirm."""
    text = compact(word)
    return bool(re.search(r"[a-z]", text) and re.search(r"\d", text)) and not MEASURE.match(text)


def _spans(required: tuple[str, ...], title: tuple[str, ...]) -> list[Span] | str:
    spans = []
    for word in required:
        if (span := word_span(title, word)) is None:
            return word
        spans.append(span)
    return spans


def model_span(q: ProductQuery, title: tuple[str, ...]) -> Span | str:
    """Where the last model word starts and where the model ends, or the first missing word."""
    spans = _spans(model_words(q), title)
    if isinstance(spans, str):
        return spans
    return max(s[0] for s in spans), max(s[1] for s in spans)


def _required(q: ProductQuery, listing: ProductIdentity) -> tuple[tuple[str, ...], Verdict, str]:
    """The words the title must hold, and the verdict it gets once it holds them."""
    asked = model_words(q)
    parts = [w for w in asked if part_number(w)]
    if not parts:
        return asked, "match", "title holds the make and model"
    shown = " ".join(compact(t) for t in (listing.title, *(v for _, v in listing.ids)))
    if any(compact(p) in shown for p in parts):
        return tuple(parts), "match", "title shows the model number"
    tokens = re.findall(r"[a-z0-9]+(?:[-/][a-z0-9]+)*", normalize(listing.title))
    others = [t for t in tokens if part_number(t) and compact(t) not in compact(parts[0])]
    if others:
        return (), "other", f"title names another model number ({others[0]})"
    rest = tuple(w for w in asked if w not in parts)
    if any(_series(w) for w in rest):
        return rest, "match", "title holds the make and series"
    return rest, "unconfirmed", "the title does not show the model number"


def _tier(asked: tuple[str, ...], title: tuple[str, ...], spans: list[Span]) -> str | None:
    have = {compact(w) for w in asked}
    for _, end in spans:
        word = title[end + 1] if end + 1 < len(title) else ""
        if word in TIERS and word not in have:
            return f"names the {word} model"
    return None


def _lists_models(q: ProductQuery, title: tuple[str, ...]) -> bool:
    """The model family named twice, each time with a number: a fit list ("iPhone 18 Pro Max
    and iPhone 17 Pro Max", "iPad Air 10.9/iPad Air 11"); eBay's brand echo has no number."""
    asked = [w for w in model_words(q) if not q.make or compact(w) != compact(q.make)]
    lead = " ".join(asked[:2]) if len(asked) >= 3 else asked[0]
    count, rest = 0, title
    while (span := phrase_span(rest, lead)) is not None:
        after = rest[span[1] + 1 : span[1] + 3]
        count += any(re.search(r"\d", w) for w in after)
        rest = rest[span[1] + 1 :]
    return count >= 2


def _before(q: ProductQuery, title: tuple[str, ...], start: int) -> bool:
    """A connector or part word before the model's last word: "Case for Sony WH-1000XM6"."""
    asked = {compact(w) for w in model_words(q)}
    lead = tuple(w for w in title[:start] if w not in asked)
    if any(re.search(rf"\b{c}\b", " ".join(lead)) for c in CONNECTORS):
        return True
    return any(word in PARTS for word in lead)


def _with_clause(title: tuple[str, ...], index: int) -> bool:
    return any(
        word in {"with", "w", "includes", "and"} for word in title[max(0, index - 6) : index]
    )


def _accessory(raw: str, title: tuple[str, ...], last: int) -> str | None:
    text = normalize(raw)
    spare = "replacement" in title and not _with_clause(title, title.index("replacement"))
    if spare or re.search(r"\b(?:case|left|right|earbud|charger)s? only\b", text):
        return "a replacement part"
    # A console camera carries the system's model name. A camera model may itself end in "Camera".
    if title[last + 1 : last + 2] == ("camera",) and (
        {"console", "playstation", "xbox"}.intersection(title[: last + 1])
        or {"nintendo", "switch"}.issubset(title[: last + 1])
    ):
        return "a camera for the console"
    for index in range(last + 1, min(last + 4, len(title))):
        grip_caps = title[index : index + 2] in {("grip", "cap"), ("grip", "caps")}
        if (title[index] in PARTS or grip_caps) and not _with_clause(title, index):
            return f"a part named after the model ({title[index]})"
    return None


_PACK = re.compile(r"\b(?:(\d+)[- ]?pack|pack of (\d+))\b")


def _pack(match: re.Match[str]) -> str:
    return match[1] or match[2]


def _named_bundle(raw: str, query: str) -> str | None:
    text = normalize(raw)
    # A four-pack is the item itself when the caller explicitly asked for four.
    asked = _PACK.search(normalize(query))
    if asked:
        found = _PACK.findall(text)
        if not found or any((a or b) != _pack(asked) for a, b in found):
            return "another pack size or pack size unstated"
        text = _PACK.sub("", text)
    if BUNDLE.search(text) or re.search(r"\bkit\b", text):
        return "a bundle"
    if re.search(r"\+\s*(?!cellular|lte|5g|unlocked)[a-z0-9]", text):
        return "a bundle (+)"
    # A camera "with 28-70mm f/3.5-5.6 II Lens" is the lens kit; the body is sold alone
    # (B&H, Walmart and Abt titles for "Sony a7 IV", read 2026-11-26).
    if re.search(r"\b(?:with|w)\b[^,|]{0,40}?\blens(?:es)?\b", text):
        return "a bundle (with a lens)"
    return None


def _with_bundle(title: tuple[str, ...], last: int) -> str | None:
    for index in range(last + 1, len(title)):
        word = title[index]
        if word in ADD_ONS and _with_clause(title, index):
            if word == "case" and OWN_CASE.intersection(title[max(0, index - 2) : index]):
                continue  # Earbuds come with their charging case ("w/ MagSafe Case").
            return f"a bundle (with {word})"
    return None


def with_add_on(title: str) -> str | None:
    """A title that sells the product with an add-on ("with a 2 Year Amber Protection Plan",
    "with HW-LS60D Photo Frame Speaker"), for a kind-of-product question."""
    return _with_bundle(words(title), -1)


def _identifiers(q: ProductQuery, listing: ProductIdentity) -> str | None:
    """A model number the page states in its identifiers must agree with the asked one."""
    numbers = [compact(w) for w in model_words(q) if re.search(r"[a-z]", normalize(w))]
    numbers = [n for n in numbers if re.search(r"\d", n) and len(n) >= 5]
    stated = [words(value) for kind, value in listing.ids if kind in {"mpn", "model"}]
    if not numbers or not stated:
        return None
    if any(word_span(tokens, n) is not None for n in numbers for tokens in stated):
        return None
    return "its stated model number is another product"


def _placed(
    q: ProductQuery, listing: ProductIdentity, title: tuple[str, ...]
) -> tuple[tuple[str, ...], list[Span] | str, Verdict, str]:
    """The words the title must hold and where they stand; Best Buy may leave out the brand."""
    required, verdict, reason = _required(q, listing)
    if verdict == "other":
        return required, reason, verdict, reason
    spans = _spans(required, title)
    if isinstance(spans, str) and reason == "title shows the model number" and title:
        # Some store cards put the part number only in the separate MFR field.
        source_ids = [words(value) for key, value in listing.ids if key in {"mpn", "model"}]
        if all(any(word_span(value, r) is not None for value in source_ids) for r in required):
            spans = [(len(title) - 1, len(title) - 1)]
    brand = model_words(q)[0]
    if isinstance(spans, str) and compact(spans) == compact(brand):
        core = core_words(required, brand)
        if brandless(required, brand, title) and not isinstance(found := _spans(core, title), str):
            return core, found, verdict, reason
    return required, spans, verdict, reason


def classify(q: ProductQuery, listing: ProductIdentity) -> tuple[Verdict, str]:
    title = words(listing.title)
    required, spans, verdict, reason = _placed(q, listing, title)
    if verdict == "other":
        return verdict, reason
    if isinstance(spans, str):
        return "other", f"title lacks {spans!r}"
    start, last = max(s[0] for s in spans), max(s[1] for s in spans)
    # Apparel merchants list a line's hooded jacket under the plain jacket's name.
    # The named style qualifier distinguishes the two even when the base words agree.
    hood = {"hooded", "hoodie", "hoody"}
    if "jacket" in required and hood.intersection(title) and not hood.intersection(required):
        return "other", "the hooded jacket"
    by_number = reason == "title shows the model number"
    cut = listing.title.rstrip().endswith(("…", "..."))
    brand = model_words(q)[0]
    # A named bundle that lists spare pads is still the product with extras, so the bundle
    # check comes before the part words that follow the model.
    checks: tuple[tuple[Verdict, Callable[[], str | None]], ...] = (
        (
            "accessory",
            lambda: "an accessory or part for the model" if _before(q, title, start) else None,
        ),
        ("other", lambda: None if by_number else _tier(required, title, spans)),
        ("accessory", lambda: "a list of fitting models" if _lists_models(q, title) else None),
        ("bundle", lambda: _named_bundle(listing.title, q.model)),
        ("accessory", lambda: _accessory(listing.title, title, last)),
        ("bundle", lambda: _with_bundle(title, last)),
        (
            "other",
            lambda: (
                None
                if by_number
                else another_product(required, brand, title, word_gaps(listing.title))
            ),
        ),
        ("other", lambda: _identifiers(q, listing)),
        ("unconfirmed", lambda: reason if verdict == "unconfirmed" else None),
        ("unconfirmed", lambda: "the title is cut short" if cut else None),
    )
    for name, check in checks:
        if found := check():
            return name, found
    return "match", reason
