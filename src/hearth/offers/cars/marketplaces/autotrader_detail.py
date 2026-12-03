"""Autotrader's subject odometer and labelled cash quote."""

import re
from decimal import Decimal
from itertools import pairwise

from hearth.models import Document
from hearth.offers.cars.contracts import CarQuery, Claim, Row
from hearth.offers.cars.marketplaces.cards import Card, autotrader_detail, identity, lines

_NUMBER = r"(?:[0-9]{1,3}(?:,[0-9]{3}){1,2}|[0-9]{1,9})"
_MILES = re.compile(rf"({_NUMBER}) mi\.?", re.I)
_CASH = re.compile(rf"\+?\s*\$({_NUMBER}(?:\.[0-9]{{2}})?)")
_QUOTES = frozenset({"listing price", "doc fee", "total price"})


def subject_document(q: CarQuery, doc: Document) -> Document:
    """Drop later vehicle headings before a generic card parser sees their fields."""
    raw = doc.markdown.splitlines()
    subject = None
    for i, text in enumerate(raw):
        if not text.startswith("#") or not (heading := lines(text)):
            continue
        if not (car := identity(heading[0].text, q)):
            continue
        if subject is None:
            if heading[0].heading == 1:
                subject = car
        elif car != subject:
            return doc.model_copy(update={"markdown": "\n".join(raw[:i])})
    return doc


def _offer(panel: tuple[str, ...], row: Row) -> tuple[Claim, ...]:
    amounts: dict[str, set[Decimal]] = {}
    for label, text in pairwise(panel):
        name = label.casefold().rstrip(":")
        if name in _QUOTES and (value := _CASH.fullmatch(text.removeprefix("\\"))):
            amounts.setdefault(name, set()).add(Decimal(value[1].replace(",", "")))
    base, fee, total = (
        amounts.get(name, set()) for name in ("listing price", "doc fee", "total price")
    )
    if len(base) != 1 or len(fee) > 1 or len(total) > 1:
        return ()
    base_price = next(iter(base))
    fee_value = next(iter(fee), None)
    total_price = next(iter(total), None)
    included = "Dealer Fees Included" in panel
    if total_price is not None and (
        fee_value is None or not included or base_price + fee_value != total_price
    ):
        return ()
    price = total_price if total_price is not None else base_price
    ref = row.refs[0].model_copy(update={"locator": f"{row.key}; Build Your Offer cash quote"})
    result = [Claim(field="ask_usd", value=price, unit="USD", refs=(ref,))]
    if total_price is not None and fee_value is not None:
        result.extend(
            (
                Claim(field="doc_fee_usd", value=fee_value, unit="USD", refs=(ref,)),
                Claim(field="fee_basis", value="Dealer Fees Included", unit=None, refs=(ref,)),
            )
        )
    return tuple(result)


def _deal(card: Card, offer: tuple[Claim, ...]) -> tuple[Claim, ...]:
    price = next((claim for claim in offer if claim.field == "ask_usd"), None)
    if price is None:
        return ()
    data = tuple(line.text for line in (*card.details, *card.prose))
    for index in range(1, len(data)):
        quote = _CASH.fullmatch(data[index - 1])
        if quote is None or Decimal(quote[1].replace(",", "")) != price.value:
            continue
        badge = re.fullmatch(
            r"(Great Price|Good Price|Fair Price|High Price)\s*[·•]\s*"
            r"\$[0-9,]+ (?:above|below) market",
            data[index],
            re.I,
        )
        if badge is None:
            continue
        observed = [Claim(field="deal_label", value=badge[1], unit=None, refs=price.refs)]
        if index >= 2 and data[index - 2] == "Price Drop":
            observed.append(
                Claim(
                    field="price_change_label", value="Price drop shown", unit=None, refs=price.refs
                )
            )
        return tuple(observed)
    return ()


def _postal_code(card: Card, row: Row, offer: tuple[Claim, ...]) -> tuple[Claim, ...]:
    if not any(c.field == "fee_basis" for c in offer):
        return ()
    places = {str(c.value) for c in row.claims if c.field == "location"}
    if len(places) != 1:
        return ()
    # Use only the ZIP on the bound dealer address. Never retain the street address.
    pattern = re.compile(rf"\b{re.escape(places.pop())} ([0-9]{{5}})$", re.I)
    digits = {
        match[1] for line in (*card.details, *card.prose) if (match := pattern.search(line.text))
    }
    if len(digits) != 1:
        return ()
    ref = row.refs[0].model_copy(update={"locator": f"{row.key}; dealer address ZIP"})
    return (Claim(field="location_zip", value=digits.pop(), unit=None, refs=(ref,)),)


def enrich(q: CarQuery, doc: Document, row: Row) -> Row:
    if not (card := autotrader_detail(lines(doc.markdown), q)):
        return row
    data = card.details
    hero_end = next((i for i, line in enumerate(data) if line.text == "Specs"), 0)
    readings = {
        int(value[1].replace(",", ""))
        for line in data[:hero_end]
        if (value := _MILES.fullmatch(line.text))
    }
    extra: list[Claim] = []
    replaced: set[str] = set()
    if len(readings) == 1:
        ref = row.refs[0].model_copy(update={"locator": f"{row.key}; subject odometer above Specs"})
        extra.append(Claim(field="miles", value=readings.pop(), unit="mi", refs=(ref,)))
        replaced.add("miles")
    start = next((i for i, line in enumerate(data) if line.text == "Build Your Offer"), None)
    if start is not None:
        panel = tuple(line.text for line in data[start + 1 : start + 22])
        end = next((i for i, text in enumerate(panel) if "monthly" in text.casefold()), len(panel))
        if offer := _offer(panel[:end], row):
            extra.extend(offer)
            extra.extend(_postal_code(card, row, offer))
            badges = _deal(card, offer)
            extra.extend(badges)
            replaced.update(("ask_usd", "fee_basis", "doc_fee_usd", *(c.field for c in badges)))
    preserved = tuple(
        claim
        for claim in row.claims
        if claim.field not in replaced
        or (claim.field == "miles" and claim.qualifier == "dealer description")
    )
    return row.model_copy(update={"claims": (*preserved, *extra)})
