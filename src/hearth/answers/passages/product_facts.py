"""The facts a buyer asks for on a product page, kept ahead of a focused reply's passages.

The reader writes a product page's facts first ("**Product** ...", "- **Price** ...",
"*Product facts from ...*"). Passages chosen for a question used to skip them, and the
page's own price, stock banner, seller and delivery lines with them (lowes.com and
homedepot.com Weber grill pages, 2026-11-26: "THIS ITEM IS OUT OF STOCK" and "$499.00"
appeared only on a second read with another question).
"""

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from hearth.answers.passages.blocks import Block, Heading, is_list_item

MAX_LINES = 12
_FACTS_END = re.compile(r"\*Product facts from [^*\n]+\.\*")
_FIELD = re.compile(r"^- \*\*([^*]+)\*\* (.+)$")
_LINK = re.compile(r"\[([^\[\]\n]*)\]\([^\s)]*\)")
# Record fields a buyer needs; brand, ratings and the description stay in the page.
_BUYER_FIELDS = (
    "Price",
    "Displayed price",
    "Declared price",
    "Availability",
    "Seller",
    "Other sellers",
    "Other offers",
    "Condition",
    "Pickup",
    "Delivery",
    "Shipping",
    "Location",
)
# Headings above other items' cards end the item's own part of the page.
_ELSEWHERE = re.compile(
    r"similar|related|recommend|pairings|also (?:viewed|bought|like)|sponsored|more from|"
    r"compare|frequently bought|best sellers|other sellers|meet your seller|reviews?\b",
    re.I,
)
# Add-ons sold with the item are not its price: protection plans, financing, accessories.
_OTHER_ITEMS = re.compile(r"\b(?:recommendations?|recommended|similar|related|sponsored)\b", re.I)
_ADD_ONS = re.compile(r"protection|\bplans?\b|financ|warrant|accessor|add-?ons?", re.I)
_INSTALMENT = re.compile(r"/mo\b|per month|payments?\b|\bAPR\b|\d-Year\b", re.I)
_MONEY = re.compile(r"[$€£¥]\s?\d")
_PRICE_WORDS = re.compile(
    r"\b(?:regular|original|list|sale|current|our|was|now)\b.{0,20}[$€£¥]\s?\d|"
    r"\bsave\s+[$€£¥]\s?\d|\b(?:sale|was|reg\.?)\s+[$€£¥]|^\+?[$€£¥]\s?\d[\d,.]*$",
    re.I,
)
_STOCK = re.compile(
    r"\b(?:in stock|out of stock|sold out|unavailable|not available|back in stock|"
    r"only \d+ left|pre-?order|back-?order(?:ed)?|discontinued)\b",
    re.I,
)
_SELLER = re.compile(r"\b(?:sold (?:and shipped )?by|shipped by|ships from|fulfilled by)\b", re.I)
_FULFIL = re.compile(
    r"\b(?:delivery|deliver(?:ing|s)? to|pickup|pick up|shipping|arrives|get it by|assembly)\b",
    re.I,
)
_IN_STOCK = re.compile(r"\bin ?stock\b|\bavailable\b", re.I)
_OUT_OF_STOCK = re.compile(r"\bout of stock\b|\bsold out\b|\bunavailable\b|\bnot available\b", re.I)
_LINE_CHARS = 160
_MARKER = re.compile(r"^(?:[-*+]|\d{1,3}[.)])\s+")


@dataclass(frozen=True, slots=True)
class ProductFacts:
    """The reader's product facts and the page that follows them."""

    title: str
    fields: tuple[tuple[str, str], ...]
    source: str
    rest: str  # the page after the facts
    lead: str  # an attribution line written above the facts, such as an archived copy's


def product_facts(markdown: str) -> ProductFacts | None:
    """The reader's product facts at the start of a page, if the page has them."""
    start = markdown.find("**Product**", 0, 2000)
    end = _FACTS_END.search(markdown, start, start + 12000) if start >= 0 else None
    if end is None:
        return None
    lines = markdown[start : end.start()].strip().splitlines()
    fields = tuple((m[1], m[2]) for line in lines[1:] if (m := _FIELD.match(line.strip())))
    return ProductFacts(
        lines[0].strip(),
        fields,
        end[0],
        markdown[end.end() :].lstrip("\n"),
        markdown[:start].strip(),
    )


def _shown(text: str) -> str:
    return " ".join(_LINK.sub(r"\1", text).split())


def _kind(line: str) -> str:
    if _INSTALMENT.search(line):
        return ""
    if _STOCK.search(line):
        return "stock"
    if _SELLER.search(line):
        return "seller"
    if _PRICE_WORDS.search(line) or (_MONEY.search(line) and len(line) <= 24):
        return "price"
    if _FULFIL.search(line):
        return "fulfil"
    return ""


def _item_lines(page: Sequence[Block]) -> Iterable[tuple[str, str]]:
    """Short lines of the item's own part of the page, with the kind of fact each states."""
    for block in page:
        if block.path and _ELSEWHERE.search(block.path[-1].title):
            return
        # A seller line can follow a protection plan under the plan's heading; its prices
        # are the plan's, not the item's.
        add_on = bool(block.path and _ADD_ONS.search(block.path[-1].title))
        text = block.text
        # Indented lines and list items with links belong to other items' cards.
        if block.kind != "prose" or text[:1].isspace() or (is_list_item(text) and "](" in text):
            continue
        for line in text.splitlines():
            shown = _shown(_MARKER.sub("", line.strip()))
            kind = _kind(shown) if shown and len(shown) <= _LINE_CHARS else ""
            if kind and not (add_on and kind == "price"):
                yield kind, shown


def _page_lines(page: Sequence[Block], stated: str, room: int) -> list[str]:
    caps = {"price": 3, "stock": 2, "seller": 2, "fulfil": 4}
    chosen: list[str] = []
    seen = {stated.casefold()}
    for kind, line in _item_lines(page):
        folded = line.casefold()
        if caps[kind] and folded not in seen and folded not in stated.casefold():
            chosen.append(line)
            seen.add(folded)
            caps[kind] -= 1
        if len(chosen) >= room:
            break
    return chosen


def _disagreement(record: str, lines: Sequence[str]) -> str:
    """A record that says in stock beside page text that says otherwise, or the reverse."""
    if not record:
        return ""
    if _OUT_OF_STOCK.search(record):
        other = next(
            (ln for ln in lines if _IN_STOCK.search(ln) and not _OUT_OF_STOCK.search(ln)), ""
        )
    elif _IN_STOCK.search(record):
        other = next((ln for ln in lines if _OUT_OF_STOCK.search(ln)), "")
    else:
        return ""
    return (
        f'Availability is stated two ways: the record says "{record}"; the page says "{other}".'
        if other
        else ""
    )


def facts_block(facts: ProductFacts, page: Sequence[Block]) -> str:
    """At most a dozen lines: the record's buyer fields, then the page's own fact lines."""
    record = [(k, v) for k, v in facts.fields if k in _BUYER_FIELDS][:MAX_LINES]
    stated = " ".join(v for _, v in record)
    extra = _page_lines(page, stated, MAX_LINES - len(record))
    availability = next((v for k, v in record if k == "Availability"), "")
    fulfilment = [v for k, v in record if k in {"Pickup", "Delivery", "Shipping"}]
    note = _disagreement(availability, [*fulfilment, *extra])
    parts = [facts.title, *(f"- **{k}** {v}" for k, v in record), *(f"- {line}" for line in extra)]
    if note:
        parts.append(note)
    return "\n".join([*([facts.lead] if facts.lead else []), *parts, "", facts.source])


def _field_words(text: str) -> tuple[str, ...]:
    return tuple(re.findall(r"[^\W_]+", _shown(text).casefold()))


def product_detail(page: tuple[Block, ...], query: str) -> tuple[Block, ...]:
    """A named specification table, complete set of field labels, or printed question and answer."""
    terms = _field_words(query)
    if len(terms) < 2:
        return ()

    # Secondary cards can repeat the very same field names with other products' values.
    def own(block: Block) -> bool:
        return not any(_OTHER_ITEMS.search(h.title) for h in block.path) and not (
            block.path and re.search(r"\breviews?\b", block.path[-1].title, re.I) is not None
        )

    tables = [
        b
        for b in page
        if b.kind == "table" and b.path and own(b) and _field_words(b.path[-1].title) == terms
    ]

    # Only fields from a single section may collectively answer a compound question.
    sections: dict[tuple[Heading, ...], list[tuple[Block, tuple[str, ...]]]] = {}
    answers: list[tuple[Block, ...]] = []
    for i, block in enumerate(page):
        if block.kind != "prose" or "](" in block.text or not own(block):
            continue
        if match := re.fullmatch(r"(?:- )?([^:\n]{1,64}):\s+\S[^\n]*", block.text):
            label = _field_words(match[1])
            if label and any(terms[j : j + len(label)] == label for j in range(len(terms))):
                sections.setdefault(block.path, []).append((block, label))
        elif block.text.rstrip().endswith("?") and i + 1 < len(page):
            question = _field_words(block.text)
            following = page[i + 1]
            if (
                any(question[j : j + len(terms)] == terms for j in range(len(question)))
                and following.path == block.path
                and following.kind == "prose"
                and following.words >= 2
                and not following.text.endswith("?")
                and not is_list_item(following.text)
                and "](" not in following.text
            ):
                answers.append((block, following))
    field_answers: list[Block] = []
    for fields in sections.values():
        if {w for _, label in fields for w in label} == set(terms):
            field_answers.extend(b for b, _ in fields)
    if field_answers:
        answers.append(tuple(field_answers))
    direct = answers[0] if len(answers) == 1 else ()
    if tables and all(b.path == tables[0].path for b in tables):
        # A tier table and the supplier's printed answer can qualify each other.
        return tuple(sorted((*tables, *direct), key=lambda b: b.start))
    return direct
