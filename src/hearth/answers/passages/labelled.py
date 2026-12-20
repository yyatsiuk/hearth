"""Keep values with the authored labels or list items that identify them."""

import re
from collections.abc import Iterator, Sequence
from dataclasses import replace
from itertools import pairwise

from hearth.answers.passages.blocks import Block, assemble
from hearth.engine.content import word_count
from hearth.text.match_text import compatible

_AMOUNT = r"[0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?"
_MONEY = re.compile(rf"\$({_AMOUNT})")
_PRODUCT_PRICE = re.compile(
    r"^- \*\*(?:(Displayed|Declared) )?Price\*\* "
    r"(?:[A-Z]{3}\s+|[$€£¥]\s*)?[0-9]",
    re.I,
)
_QUOTED_PRICE = re.compile(r"\b(displayed|visible|declared) price\b", re.I)
_PRICE_LINE = re.compile(rf"^\${_AMOUNT}(?:\s*[-\u2013]\s*\${_AMOUNT})?$")
_LIMIT = re.compile(rf"\b(?:under|below|less than)\s+\$({_AMOUNT})", re.I)
_ADDRESS = re.compile(r"^\d+ +[\w.]+ +\w")
_SHORT_LABEL = re.compile(r"^[A-Z][\w]*(?: [\w]+){0,4}:?$")
_LINK_LABEL = re.compile(r"^\[([^\n\[\]]+)\]\(https?://[^\s)]+\)$")
_FOOTNOTE_LABEL = re.compile(r"^([^\n\[\].!?]{3,55})\[\d+\]\(https?://[^\s)]+#[^\s)]+\)$")
_TITLE_LINE = re.compile(r"^[A-Z][A-Za-z\s/&-]{2,50}$")
_STORAGE = re.compile(r"\b\d+\s*[GT]B\b", re.I)
_WORD = re.compile(r"[^\W_]+")
_PRICE_TERMS = {"cheap", "cheapest", "cost", "costs", "fuel", "price", "prices", "rent", "rents"}
_SCOPE_TERMS = {"cheap", "cheapest", "cost", "costs", "price", "prices", "rent", "rents"}


def product_prices(page: Sequence[Block], query: str) -> Iterator[int]:
    """Reserve the product preamble's actual price when the question asks for it."""
    if not page or not page[0].text.startswith("**Product** "):
        return
    if not _SCOPE_TERMS.intersection(_WORD.findall(query.casefold())):
        return
    requested = {label.casefold() for label in _QUOTED_PRICE.findall(query)}
    if "visible" in requested:
        requested.add("displayed")
    prices = []
    for i, block in enumerate(page[1:], 1):
        if not block.text.startswith("- **") or block.path != page[0].path:
            break
        if field := _PRODUCT_PRICE.match(block.text):
            prices.append((i, compatible(field[1] or "").casefold()))
    explicit = tuple(i for i, label in prices if label in requested)
    yield from explicit or (i for i, _ in prices)


def product_price_history(page: tuple[Block, ...], query: str) -> tuple[Block, ...]:
    prices = set(product_prices(page, query))
    if not prices:
        return page
    # The same numeric price on two different products is two separate observations.
    title = page[0].text
    return tuple(
        replace(block, source=f"{title}\n{block.source}") if i in prices else block
        for i, block in enumerate(page)
    )


def _record(block: Block, parts: Sequence[Block], *, omitted: int = 0) -> Block:
    text = parts[0].text + "".join(
        (
            right.joiner
            if right.source == left.source and right.word_start == left.word_start + left.words
            else "\n\n"
        )
        + right.text
        for left, right in pairwise(parts)
    )
    return replace(block, text=text, source=text, words=word_count(text), omitted_records=omitted)


def _same_scope(anchor: Block, following: Block) -> bool:
    return following.kind == "prose" and following.path == anchor.path


def _field_pair(label: Block, value: Block) -> bool:
    text = label.text
    return (
        label.kind == "prose"
        and bool(_SHORT_LABEL.fullmatch(text))
        and _same_scope(label, value)
        and bool(value.text)
        and len(value.text) <= 320
        and "\n" not in value.text
        and not value.text.startswith(("<!--", "[ ]", "-", "*"))
    )


def _column_label(value: Block, query: frozenset[str]) -> bool:
    text = value.text
    words = _WORD.findall(compatible(text).lower())
    return (
        bool(_SHORT_LABEL.fullmatch(text.strip("*_ ")))
        and not any(c.isdigit() for c in text)
        and any(w in query or w.removesuffix("s") in query for w in words)
    )


def field_pairs(page: Sequence[Block], query: frozenset[str]) -> Iterator[tuple[str, Block, float]]:
    end = 0
    for i in range(len(page) - 3):
        if i < end:
            continue
        label1, value1, label2, value2 = page[i : i + 4]
        if label1.path != label2.path or not (
            _field_pair(label1, value1) and _field_pair(label2, value2)
        ):
            continue
        # A currency followed by "Total" is one priced value. The next merchant
        # or title is not a second field's value.
        if _PRICE_LINE.fullmatch(value1.text) and label2.text.casefold() == "total":
            continue
        # Two queried labels in the same alternating run establish the value boundaries.
        # Requiring two also keeps ordinary prose headings out of this path.
        terms = [
            set(_WORD.findall(compatible(label.text).lower())).intersection(query)
            for label in (label1, label2)
        ]
        if not terms[0] or not terms[1] or terms[0] & terms[1]:
            continue
        # A "value" that names a queried word and holds no number is the next column
        # label: flightaware.com's "Date / Departure / Arrival / Aircraft" and
        # broadway.com's "SECTION / LOW PRICE / HIGH PRICE" were read as two fields with
        # their values, and the replies showed those labels and no time or price.
        if any(_column_label(value, query) for value in (value1, value2)):
            continue
        parts = [label1, value1, label2, value2]
        for j in range(i + 4, min(i + 10, len(page) - 1), 2):
            label, value = page[j : j + 2]
            if not (
                label.path == label1.path
                and _field_pair(label, value)
                and any(
                    w in query or w.removesuffix("s") in query
                    for w in _WORD.findall(compatible(label.text).lower())
                )
            ):
                break
            parts.extend((label, value))
        end = i + len(parts)
        yield label1.text, _record(label1, parts), 9.0


def footnoted_fields(
    page: Sequence[Block], query: frozenset[str]
) -> Iterator[tuple[str, Block, float]]:
    found = []
    for i, anchor in enumerate(page):
        match = _FOOTNOTE_LABEL.fullmatch(anchor.text)
        if not match or not anchor.path or anchor.kind != "prose":
            continue
        words = set(_WORD.findall(compatible(match[1]).lower()))
        terms = words & query
        if not terms and not ("capacity" in words and "storage" in query):
            continue
        parts = [anchor]
        size = 0
        for child in page[i + 1 : i + 32]:
            if (
                not _same_scope(anchor, child)
                or not child.text
                or _TITLE_LINE.fullmatch(child.text)
                or _FOOTNOTE_LABEL.fullmatch(child.text)
            ):
                break
            size += len(child.text) + 2
            if size > 2500:
                break
            parts.append(child)
        record = _record(anchor, parts)
        if not terms and _STORAGE.search(record.text):
            terms = {"storage"}
        if terms and len(parts) >= 3 and sum("**" in p.text for p in parts) >= 2:
            found.append((" ".join(sorted(terms)), record, 2.0))
    if len(found) >= 2:
        yield from found


def headed_prices(
    page: Sequence[Block], query: frozenset[str]
) -> Iterator[tuple[str, Block, float]]:
    if not query & (_SCOPE_TERMS | {"fare", "fares", "pricing", "msrp"}):
        return
    for i, anchor in enumerate(page):
        if anchor.kind != "prose" or not anchor.path or (i and page[i - 1].path == anchor.path):
            continue
        heading = anchor.path[-1]
        label = heading.title
        if not query.intersection(_WORD.findall(compatible(label).lower())):
            continue
        parts = []
        for child in page[i : i + 7]:
            if (
                not _same_scope(anchor, child)
                or not child.text
                or _LINK_LABEL.fullmatch(child.text)
            ):
                break
            if len(child.text) > 350 or child.text.startswith(("- ", "* ")):
                break
            parts.append(child)
        if not any(re.match(r"^\$\s*\d", part.text) for part in parts[:4]):
            continue
        record = _record(anchor, parts)
        if addendum := _priced_detail(page[i + len(parts) : i + 30], record, query):
            # A child heading can hold a requested quantity included with the price.
            text = "\n\n".join((addendum.path[-1].line, addendum.text))
            record = _record(anchor, (*parts, replace(addendum, text=text)))
        yield label, record, 4.0


def _priced_detail(page: Sequence[Block], record: Block, query: frozenset[str]) -> Block | None:
    missing = {w for w in query if len(w) >= 4 and w not in compatible(record.text).lower()}
    for child in page:
        parent = record.path[:-1]
        if child.path[: len(parent)] != parent:
            break
        if child.path[: len(record.path)] != record.path:
            heading = child.path[len(parent) : len(parent) + 1]
            # A sibling like "Features included:" can introduce a continuation list.
            if not heading or not heading[0].title.endswith(":") or not child.text.startswith("- "):
                break
        if (
            child.path != record.path
            and child.kind == "prose"
            and len(child.text) < 180
            and re.search(r"\d", child.text)
            and missing.intersection(_WORD.findall(compatible(child.text).lower()))
        ):
            return child
    return None


def _list_records(page: Sequence[Block]) -> Iterator[tuple[Block, float]]:
    for i, item in enumerate(page):
        if item.kind != "prose" or not item.text.startswith(("- ", "* ", "+ ")):
            continue
        parts = [item]
        for child in page[i + 1 : i + 18]:
            if not _same_scope(item, child) or not child.text.startswith(("  ", "\t")):
                break
            parts.append(child)
        price = next((p.text.strip() for p in parts if _PRICE_LINE.fullmatch(p.text.strip())), "")
        if price:
            yield _record(item, parts), _amount(price)


def _link_records(page: Sequence[Block]) -> Iterator[tuple[Block, float]]:
    for i, item in enumerate(page[:-1]):
        address = page[i + 1]
        if (
            item.kind != "prose"
            or not _LINK_LABEL.fullmatch(item.text)
            or not _same_scope(item, address)
            or not _ADDRESS.match(address.text)
        ):
            continue
        parts = [item, address]
        for child in page[i + 2 : i + 7]:
            text = child.text
            if (
                not _same_scope(item, child)
                or not text
                or text.startswith(("[", "-", "!"))
                or "\n" in text
                or len(text) > 160
            ):
                break
            parts.append(child)
            if _PRICE_LINE.fullmatch(text):
                yield _record(item, parts), _amount(text)
                break


def _amount(price: str) -> float:
    return max(float(m.replace(",", "")) for m in _MONEY.findall(price))


def priced_list(
    page: Sequence[Block], query: str, words: frozenset[str], limit: int
) -> Block | None:
    if not (_PRICE_TERMS & words):
        return None
    ceiling = _LIMIT.search(query)
    records = [*_list_records(page), *_link_records(page)]
    groups: dict[tuple[str, ...], list[tuple[Block, float]]] = {}
    for block, amount in records:
        path = tuple(h.title for h in block.path)
        groups.setdefault(path, []).append((block, amount))
    for path, priced in groups.items():
        # The section must describe these prices. A sidebar of related offers
        # on a product or fee page is not a price list for the requested item.
        context = set(_WORD.findall(compatible(" ".join(path)).lower()))
        if len(priced) < 3 or not (context & _SCOPE_TERMS) or len(words & context) < 2:
            continue
        candidates = [(b, p) for b, p in priced if not ceiling or p < _amount(ceiling[0])]
        if "cheapest" in words:
            candidates.sort(key=lambda entry: entry[1])
        shown: list[Block] = []
        for candidate, _ in candidates:
            if len(shown) == 3:
                break
            trial = sorted([*shown, candidate], key=lambda block: block.start)
            block = _record(trial[0], trial, omitted=len(priced) - len(trial))
            if len(assemble((block,))[0]) <= limit:
                shown = trial
        if shown:
            return _record(shown[0], shown, omitted=len(priced) - len(shown))
    return None
