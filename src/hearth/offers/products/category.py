"""Category questions ("a 65-inch OLED TV at most $1,500"): no one product is asked.

Rows whose titles show every asked feature are grouped into distinct products by model
identity: brand, series and size ("LG C5 65"), or a maker's model number (OLED65C5PUA),
which joins its series group when it holds that series and size. One row per product
gives its lowest store-page price; no single product is "the" answer.
"""

import re
from decimal import Decimal
from typing import Annotated

from pydantic import AfterValidator, ConfigDict, Field, StrictStr

from hearth.models import Frozen
from hearth.offers.cars.contracts import LIMIT_CAP, Coverage
from hearth.offers.products.contracts import Listing
from hearth.offers.products.identity import part_number, with_add_on
from hearth.offers.products.labels import label
from hearth.offers.products.lexicon import BUNDLE, CONNECTORS, MEASURE, PARTS
from hearth.offers.products.query import Market, _Feature, _Price, _selector
from hearth.offers.products.stock import unpriced_reason
from hearth.offers.products.text import compact, has_phrase, normalize, words
from hearth.offers.products.variants import condition_exclusion

# Words before the brand in a title ("Restored", "65 Inch Class LG ...").
_SKIP = frozenset(
    ("new", "restored", "refurbished", "renewed", "open", "box", "pre", "owned", "inch", "class")
)
_SPECS = (
    ("resolution", re.compile(r"\b(8k|4k|uhd|qhd|fhd|1080p|1440p|2160p)\b")),
    ("panel", re.compile(r"\b(qd-oled|oled|neo qled|qled|mini[- ]led|qned|nanocell|ips|va)\b")),
    ("refresh", re.compile(r"\b(\d{2,3} ?hz)\b")),
    ("year", re.compile(r"\b(20[12]\d)\b")),
)
# A size or capacity in the query's words: "65 inch", "6 quart", "512GB", "2 TB".
_QUERY_MEASURE = re.compile(r"\b(\d+(?:\.\d+)?) (inch|quart)\b|\b(\d+) ?(gb|tb)\b")
# A year or a bare number is not a series either.
_SERIES_SKIP = re.compile(r"^(?:20[12]\d|\d+)$")


class CategoryQuery(Frozen):
    """Words that name a kind of product, and the features every row must show."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    query: Annotated[StrictStr, AfterValidator(_selector)]
    features: Annotated[tuple[_Feature, ...], Field(max_length=6)] = ()
    market: Market = "new"
    min_price: _Price | None = None
    max_price: _Price | None = None
    limit: Annotated[int, Field(ge=1, le=LIMIT_CAP)] = 10

    @property
    def required(self) -> tuple[str, ...]:
        """What every row must show: the features, and a size or capacity the words state
        ("65 inch", "6 quart", "512gb") whether or not features are given; without features,
        every other query word as well. A 55-inch TV had led "65 inch OLED TV" (2026-11-26)."""
        text = normalize(self.query)
        measures = tuple(
            m[0].replace(" ", "") if m[3] else m[0] for m in _QUERY_MEASURE.finditer(text)
        )
        held = {compact(f) for f in self.features}
        extra = tuple(m for m in measures if compact(m) not in held)
        if self.features:
            return (*self.features, *extra)
        rest = _QUERY_MEASURE.sub(" ", text).split()
        return (*measures, *rest)


class CategoryProduct(Frozen):
    key: str
    # A short name for the summary: brand, series and size, or the model number.
    label: str
    name: str
    model_number: str | None
    lowest: Decimal
    store: str
    url: str
    stores: int
    offers: int
    specs: tuple[str, ...]
    # False when the product's prices were seen only through an aggregator.
    confirmed: bool
    condition_note: str | None = None


class CategoryReport(Frozen):
    query: CategoryQuery
    offers_read: int
    matched: int
    products: tuple[CategoryProduct, ...]
    left_out: tuple[tuple[str, int], ...]
    coverage: tuple[Coverage, ...]
    notes: tuple[str, ...] = ()
    # Refused stores the user's browser could read once set up as connected shops.
    owner_hint: tuple[str, ...] = ()


def _excluded(q: CategoryQuery, row: Listing) -> str | None:
    title = words(row.title)
    missing = next((f for f in q.required if has_phrase(title, f) is None), None)
    if missing:
        return f"without {missing!r}"
    text = " ".join(title)
    if any(re.search(rf"\b{c}\b", text) for c in CONNECTORS) or PARTS & set(title):
        return "accessories"
    if BUNDLE.search(normalize(row.title)) or with_add_on(row.title):
        return "bundles"
    low, high = q.min_price, q.max_price
    if (low is not None and row.price < low) or (high is not None and row.price > high):
        return "outside the price bounds"
    return unpriced_reason(row) or condition_exclusion(q.market, row)


def _identity(row: Listing) -> tuple[str, str | None, str | None, str | None]:
    """Brand, series, size and model number as the title states them."""
    title = words(row.title)
    brand = next((w for w in title if w.isalpha() and w not in _SKIP), "")
    size = next((title[i - 1] for i, w in enumerate(title) if w == "inch" and i), None)
    tokens = re.findall(r"[a-z0-9]+(?:-[a-z0-9]+)*", normalize(row.title))
    number = next((t for t in tokens if part_number(t)), None)
    series = next(
        (
            w
            for w in title
            if re.search(r"[a-z]", w)
            and re.search(r"\d", w)
            and not part_number(w)
            and not _SERIES_SKIP.match(w)
            and not MEASURE.match(w)
            and w != size
        ),
        None,
    )
    if series is None and "bravia" in title:
        index = title.index("bravia")
        series = " ".join(title[index : index + 2])
    return brand, series, size, number.upper().replace("-", "") if number else None


def _keys(rows: list[Listing]) -> list[str]:
    found = [_identity(row) for row in rows]
    series_keys = {(b, s, z) for b, s, z, _ in found if s and z}
    keys = []
    for row, (brand, series, size, number) in zip(rows, found, strict=True):
        if series and size:
            keys.append(f"{brand} {series} {size}")
            continue
        # A model number joins the series group whose series and size it holds (OLED65C5PUA),
        # the longest such series when two fit (QN65S85HA holds S85H and S85HA); set order had
        # made that choice differ from one run to the next.
        fitting = [
            (b, s, z)
            for b, s, z in series_keys
            if number and b == brand and compact(s) in number.casefold() and z in number
        ]
        best = max(fitting, key=lambda k: (len(compact(k[1])), k), default=None)
        joined = " ".join(best) if best else None
        keys.append(joined or (number.casefold() if number else compact(row.title)))
    return keys


_CASE = {
    "neo qled": "Neo QLED",
    "mini-led": "Mini-LED",
    "mini led": "Mini-LED",
    "nanocell": "NanoCell",
}


def _spec(value: str) -> str:
    if value in _CASE:
        return _CASE[value]
    if value.endswith("hz"):
        return value.replace(" ", "").removesuffix("hz") + "Hz"
    return value if value.isdigit() else value.upper()


def _specs(rows: list[Listing]) -> tuple[str, ...]:
    text = " ".join(normalize(r.title) for r in rows)
    sizes = dict.fromkeys(re.findall(r"(\d+(?:\.\d+)?) inch", text))
    found = [f"{size} inch" for size in sizes][:1]
    for _, pattern in _SPECS:
        if match := pattern.search(text):
            found.append(_spec(match[1]))
    return tuple(dict.fromkeys(found))


def _product(key: str, rows: list[Listing], sized: bool) -> CategoryProduct:
    pages = [r for r in rows if r.via is None]
    best = min(pages or rows, key=lambda r: r.price)
    numbers = [n for r in rows if (n := _identity(r)[3])]
    brand, series, size, number = _identity(best)
    return CategoryProduct(
        key=key,
        label=label(best.title, brand, series, size, number, sized),
        name=best.title[:100],
        model_number=numbers[0] if numbers else None,
        lowest=best.price,
        store=f"{best.store} via {best.via}" if best.via else best.store,
        url=best.url,
        stores=len({r.store for r in rows}),
        offers=len(rows),
        specs=_specs(rows),
        confirmed=bool(pages),
        condition_note=(
            "condition not stated; sold by the store"
            if best.sold_by == "store" and not best.via and best.condition is None
            else None
        ),
    )


def group(
    q: CategoryQuery,
    rows: tuple[Listing, ...],
    coverage: tuple[Coverage, ...],
    notes: tuple[str, ...],
) -> CategoryReport:
    left: dict[str, int] = {}
    kept: list[Listing] = []
    for row in rows:
        if reason := _excluded(q, row):
            left[reason] = left.get(reason, 0) + 1
        else:
            kept.append(row)
    groups: dict[str, list[Listing]] = {}
    sized = any(" inch" in f for f in q.required)
    for key, row in zip(_keys(kept), kept, strict=True):
        groups.setdefault(key, []).append(row)
    products = sorted(
        (_product(key, members, sized) for key, members in groups.items()),
        key=lambda p: (not p.confirmed, p.lowest),
    )
    return CategoryReport(
        query=q,
        offers_read=len(rows),
        matched=len(kept),
        products=tuple(products),
        left_out=tuple(sorted(left.items(), key=lambda item: -item[1])),
        coverage=coverage,
        notes=notes,
    )
