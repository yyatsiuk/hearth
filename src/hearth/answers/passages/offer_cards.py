"""Bind a displayed rental total to the vehicle card that owns it."""

import re
from collections.abc import Iterator, Sequence

from hearth.answers.passages.blocks import Block, assemble
from hearth.answers.passages.labelled import _PRICE_LINE, _record
from hearth.text.match_text import compatible

_CLASS = re.compile(r"or similar ([a-z][a-z -]{0,28})", re.I)
_ATTACHED_TOTAL = re.compile(r"(\$[\d,.]+)\s*Total", re.I)
_CLASS_ALIAS = {"intermediate": "midsize"}
_MAX_CARD_BLOCKS = 32


def _offers(
    page: Sequence[Block], phrase: str, words: frozenset[str]
) -> Iterator[tuple[int, Block]]:
    for i in range(1, len(page) - 1):
        vehicle, label = page[i - 1 : i + 1]
        if not (match := _CLASS.fullmatch(label.text.strip())) or vehicle.path != label.path:
            continue
        category = re.sub(r"\bmid[- ]size\b", "midsize", match[1].casefold())
        aliases = {category, _CLASS_ALIAS.get(category, category)}
        if not any(f" {name} " in phrase for name in aliases) or not 0 < vehicle.words <= 8:
            continue
        location = None
        for j in range(i + 1, min(i + _MAX_CARD_BLOCKS, len(page))):
            block = page[j]
            if (
                block.path != label.path
                or block.text.startswith(("[Image:", "[[Image:"))
                or (j + 1 < len(page) and _CLASS.fullmatch(page[j + 1].text.strip()))
            ):
                break
            if ":" in block.text and words.intersection(compatible(block.text).casefold().split()):
                location = block
            price: tuple[Block, ...]
            if _ATTACHED_TOTAL.fullmatch(block.text):
                price = (block,)
            elif (
                block.text.casefold() == "total"
                and j >= i + 3
                and _PRICE_LINE.fullmatch(page[j - 1].text)
            ):
                price = tuple(page[j - 2 : j + 1])
            else:
                continue
            context = (vehicle, label, location) if location else (vehicle, label)
            yield int(location is not None), _record(vehicle, (*context, *price))
            break


def rental_cards(
    page: Sequence[Block], phrase: str, words: frozenset[str], limit: int
) -> tuple[Block, ...]:
    if "car" not in words or not {"total", "price"} & words:
        return ()
    phrase = re.sub(r"\bmid[- ]size\b", "midsize", phrase)
    offers = list(_offers(page, phrase, words))
    if not offers:
        return ()
    strongest = max(score for score, _ in offers)
    visible: list[Block] = []
    for score, offer in offers:
        if score == strongest and len(assemble((*visible, offer))[0]) <= limit:
            visible.append(offer)
    return tuple(visible)
