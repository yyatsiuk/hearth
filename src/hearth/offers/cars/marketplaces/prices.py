"""Read cash, changes and fee terms from labelled or unambiguous card text."""

import re
from datetime import date
from decimal import Decimal
from itertools import pairwise

from hearth.offers.cars.contracts import Claim, Ref
from hearth.offers.cars.marketplaces.cards import Card, pieces

_NUM = r"(?:[0-9]{1,3}(?:,[0-9]{3}){1,3}|[0-9]{1,12})"
_MONEY = rf"\$\s*({_NUM}(?:\.[0-9]{{2}})?)"
_CASH = re.compile(
    r"(?:(?:asking price|advertised price|listing price|listed price|cash price|"
    r"sale price|our price|price|buy for)"
    rf"\s*:?\s*)?{_MONEY}",
    re.I,
)
_CURRENT = re.compile(rf"(?:current price|now)\s*:?\s*{_MONEY}", re.I)
_PRIOR = re.compile(rf"(?:previous price|original price|was|reg(?:ular)?\.?)\s*:?\s*{_MONEY}", re.I)
_DROP = re.compile(rf"(?:price drop\s*:?|price reduced by)\s*{_MONEY}", re.I)
_SHIP = re.compile(rf"(?:shipping|delivery)(?: fee)?\s*:\s*{_MONEY}", re.I)
_DEALER_FEE = r"(?:dealer|documentation|doc)(?: processing)? fees?"
_AMOUNT_AND_FEE = re.compile(rf"{_MONEY}\s+{_DEALER_FEE}", re.I)
_FEE_PANEL = re.compile(rf"{_DEALER_FEE}\s*\({_MONEY}\)\s+included", re.I)
_INCLUDED = re.compile(
    rf"(?:price includes {_AMOUNT_AND_FEE.pattern}|"
    rf"includ(?:es|ing) (?:a |the )?{_AMOUNT_AND_FEE.pattern}|"
    rf"{_AMOUNT_AND_FEE.pattern} included(?: in (?:the )?price)?|"
    rf"(?:dealer )?fees(?: and (?:dealer )?add-ons)? included(?: in (?:the )?price)?|"
    rf"price includes (?:dealer )?fees(?: and (?:dealer )?add-ons)?)",
    re.I,
)
_TAX = re.compile(
    r"(?:tax(?:es)?(?:,? (?:title|license|registration)){0,3}"
    r"(?:,? and (?:title|license|registration))? (?:not included|excluded|extra)|"
    r"(?:price )?excludes? (?:sales )?tax(?:es)?(?:,? (?:title|license|registration)){0,3}"
    r"(?:,? and (?:title|license|registration))?)",
    re.I,
)
_NO_HISTORY = re.compile(r"No price (?:change )?history(?: available)?", re.I)
_DAYS = re.compile(rf"({_NUM})\s+days? on (?:the )?(?:market|site)", re.I)
_DAYS_LABEL = re.compile(r"Days on (?:the )?market", re.I)
_MARKET = re.compile(rf"{_MONEY}\s+(above|below)\s+(?:the )?(?:market )?average", re.I)
_LISTED = re.compile(r"(?:Listed(?: on)?|Listing date)\s*:\s*(\d{4}-\d{2}-\d{2})", re.I)
_STANDALONE_LABEL = re.compile(
    r"(?:asking|advertised|listing|listed|cash|sale|our|current|previous|original) price|"
    r"monthly payment|monthly|est\.? monthly payment|estimated payment|payment estimate|"
    r"down payment|MSRP|price drop|dealer fee|doc fee|shipping|delivery|purchase price|"
    r"selling price|out.the.door price|tax(?:es)?|discount|savings",
    re.I,
)


def _decimal(text: str) -> Decimal:
    return Decimal(text.replace(",", ""))


def _prices(
    text: tuple[str, ...],
) -> tuple[tuple[str, Decimal, str], ...]:
    found: dict[str, dict[Decimal, str]] = {}
    for i, piece in enumerate(text):
        value = _label_bare_price(text, i, piece)
        for field, pattern in (
            ("current", _CURRENT),
            ("cash", _CASH),
            ("prior_ask_usd", _PRIOR),
            ("drop_usd", _DROP),
            ("shipping_usd", _SHIP),
        ):
            if match := pattern.fullmatch(value.removesuffix(".")):
                found.setdefault(field, {}).setdefault(_decimal(match[1]), match[0])
                break
    cash, current = found.pop("cash", {}), found.pop("current", {})
    asks = cash | current
    if len(asks) == 1:
        found["ask_usd"] = asks
    return tuple(
        (field, next(iter(values)), next(iter(values.values())))
        for field, values in found.items()
        if len(values) == 1
    )


def _label_bare_price(text: tuple[str, ...], index: int, piece: str) -> str:
    if index and re.fullmatch(_MONEY, piece.rstrip(".")):
        previous = text[index - 1].rstrip(":")
        if _STANDALONE_LABEL.fullmatch(previous):
            return f"{previous}: {piece}"
    return piece


def _ref(ref: Ref, label: str) -> tuple[Ref, ...]:
    return (ref.model_copy(update={"locator": f"{ref.locator}; {label}"}),)


_BARE_AT_ASK = re.compile(r"[0-9]{1,3}(?:,[0-9]{3}){1,2}")
_AT_PRICE_TAG = re.compile(
    r"(?:great|good|fair|high) price|dealer fees(?: and add-ons)? included", re.I
)


def _autotrader_card_ask(text: tuple[str, ...], ref: Ref) -> Claim | None:
    # On the US listing card a bare price precedes a deal badge or the fee inclusion label.
    if re.search(r"\b(?:CAD|EUR|GBP|AUD|CNY|MXN)\b", " ".join(text), re.I):
        return None
    prices = {
        _decimal(value)
        for value, badge in pairwise(text)
        if _BARE_AT_ASK.fullmatch(value) and _AT_PRICE_TAG.fullmatch(badge)
    }
    if len(prices) != 1:
        return None
    return Claim(
        field="ask_usd",
        value=prices.pop(),
        unit="USD",
        refs=_ref(ref, "advertised card price"),
        qualifier="USD assumed from the platform",
    )


def price_claims(card: Card, ref: Ref) -> tuple[Claim, ...]:
    cash = tuple(p for line in card.details for p in pieces(line))
    if ref.source == "autolist":
        # The separate market comparison shows two more amounts beside the advertised offer.
        boundary = next(
            (
                i
                for i, value in enumerate(cash)
                if value.casefold() in {"price analysis", "price insights"}
            ),
            len(cash),
        )
        cash = cash[:boundary]
    history = tuple(p for line in card.price_history for p in pieces(line))
    # A dated history table may have several prices. Only explicit same-listing labels apply.
    history_prices = tuple(p for p in history if _PRIOR.fullmatch(p) or _DROP.fullmatch(p))
    claims = [
        Claim(field=field, value=value, unit="USD", refs=_ref(ref, field), qualifier=label)
        for field, value, label in _prices((*cash, *history_prices))
    ]
    if (
        ref.source == "autotrader"
        and card.title.links
        and not any(c.field == "ask_usd" for c in claims)
        and (assumed := _autotrader_card_ask(cash, ref))
    ):
        claims.append(assumed)
    amounts = {claim.field: claim for claim in claims}
    ask, prior = amounts.get("ask_usd"), amounts.get("prior_ask_usd")
    if ask and prior and "drop_usd" not in amounts:
        assert isinstance(ask.value, Decimal) and isinstance(prior.value, Decimal)
        if prior.value > ask.value:
            claims.append(
                Claim(
                    field="drop_usd",
                    value=prior.value - ask.value,
                    unit="USD",
                    refs=(*prior.refs, *ask.refs),
                    qualifier="previous minus current advertised ask",
                )
            )
    if ask:
        panel_fees = tuple(
            line.text for line in card.prose if _FEE_PANEL.fullmatch(line.text.rstrip("."))
        )
        claims.extend(_terms((*cash, *panel_fees), ref, ask.refs))
    # Autolist's detail places the displayed day count immediately above its label.
    age = (
        f"{left} {right}"
        for left, right in pairwise(history)
        if re.fullmatch(_NUM, left) and _DAYS_LABEL.fullmatch(right)
    )
    claims.extend(_age_and_history((*cash, *history, *age), ref))
    return tuple(claims)


def _terms(text: tuple[str, ...], ref: Ref, ask_refs: tuple[Ref, ...]) -> tuple[Claim, ...]:
    terms: list[Claim] = []
    refs = (*ask_refs, *_ref(ref, "advertised price terms"))
    for value in text:
        # Terms often arrive as two adjacent sentences under the price, including C18.
        for part in re.split(r"(?<=[.!])\s+", value):
            sentence = part.rstrip(".")
            panel = _FEE_PANEL.fullmatch(sentence)
            if panel or _INCLUDED.fullmatch(sentence):
                terms.append(Claim(field="fee_basis", value=sentence, unit=None, refs=refs))
                if match := panel or _AMOUNT_AND_FEE.search(sentence):
                    terms.append(
                        Claim(
                            field="doc_fee_usd",
                            value=_decimal(match[1]),
                            unit="USD",
                            refs=refs,
                            qualifier=match[0] + " included in advertised ask",
                        )
                    )
            if _TAX.fullmatch(sentence):
                terms.append(Claim(field="tax_basis", value=sentence, unit=None, refs=refs))
    return tuple(_unique(terms))


def _unique(claims: list[Claim]) -> list[Claim]:
    return list({(c.field, c.value, c.qualifier): c for c in claims}.values())


def _age_and_history(text: tuple[str, ...], ref: Ref) -> tuple[Claim, ...]:
    claims: list[Claim] = []
    for value in text:
        refs = _ref(ref, "price history / listing age")
        if match := _DAYS.fullmatch(value):
            claims.append(
                Claim(
                    field="days_listed",
                    value=int(match[1].replace(",", "")),
                    unit="days",
                    refs=refs,
                    qualifier=value,
                )
            )
        elif _NO_HISTORY.fullmatch(value):
            claims.append(Claim(field="price_history_label", value=value, unit=None, refs=refs))
        elif match := _MARKET.fullmatch(value):
            sign = 1 if match[2].casefold() == "above" else -1
            claims.append(
                Claim(
                    field="market_delta_usd",
                    value=sign * _decimal(match[1]),
                    unit="USD",
                    refs=refs,
                    qualifier=value,
                )
            )
        elif match := _LISTED.fullmatch(value):
            try:
                listed = date.fromisoformat(match[1])
            except ValueError:
                continue
            claims.append(Claim(field="listed_on", value=listed.isoformat(), unit=None, refs=refs))
    return tuple(_unique(claims))
