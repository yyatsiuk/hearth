"""Explicit auction outcome, cash and time labels."""

import re
from dataclasses import dataclass

from hearth.offers.cars.contracts import Claim

from ._evidence import Evidence, event
from ._markdown import Label

_COUNTDOWN = re.compile(
    r"\b(?:\d{1,2}\s+(?:days?|hours?|minutes?|seconds?)\s*(?:and\s+)?){1,4}"
    r"(?:left|remaining)\b",
    re.I,
)
_RANGE_CLOCK = re.compile(r"^(?:\d{1,2}:)?\d{1,2}:\d{2}(?::\d{2})?$")
_ENDING = re.compile(r"^(Sold for|Sold|Bid to|For Sale)\s*:?\s*((?:\$|USD\s+).+)$", re.I)
_RESERVED = re.compile(r"^(?:Reserve (?:Not |Was Not )?Met|No Reserve)[.!]?$", re.I)
_SOLD_TO = re.compile(r"^Sold to [^\r\n]{1,100} for (\$[\d,.]+)$", re.I)
_FLAT_BID = re.compile(
    r"^(?P<amount>.+?)\s+(?P<clock>\d{1,2}\s+(?:days?|hours?|minutes?|seconds?))$",
    re.I,
)


@dataclass(frozen=True)
class Outcome:
    label: Label
    amount: Claim
    dates: tuple[Claim, ...]


def _endings(e: Evidence, *, closed_stats: bool = False) -> tuple[Outcome, ...]:
    entries: list[Label] = list(e.section.labels("Sold for", "Sold", "Bid to", "For Sale"))
    if e.ref.source == "cars_bids":
        entries.extend(e.section.labels("Sold After for"))
    entries.extend(
        Label(match[1], match[2], number)
        for number, line in e.section.visible()
        if (match := _ENDING.fullmatch(line.split(" · ")[0])) is not None
    )
    if closed_stats:
        # The detail stats may show a "Sold to" label with the amount on the next line.
        entries.extend(e.section.labels("Sold to"))
        entries.extend(
            Label("Sold to", match[1], number)
            for number, line in e.section.visible()
            if (match := _SOLD_TO.fullmatch(line)) is not None
        )
    result: dict[tuple[str, object, int], Outcome] = {}
    for label in entries:
        name = label.name.casefold()
        if name == "sold" and e.ref.source == "cars_bids":
            continue  # Cars & Bids explicitly labels transactions as Sold for.
        if name == "sold" and e.ref.source == "bat":
            continue
        raw_price, _, inline_date = label.value.partition(" on ")
        if (amount := e.usd(raw_price)) is None:
            continue
        field = {"bid to": "high_bid_usd", "for sale": "ask_usd"}.get(name, "sold_price_usd")
        dates = _outcome_dates(e, label, inline_date)
        price = e.claim(field, amount, label, unit="USD", qualifier=label.name)
        result[name, amount, label.line] = Outcome(label, price, dates)
    return tuple(result.values())


def _outcome_dates(e: Evidence, label: Label, inline: str) -> tuple[Claim, ...]:
    if dated := e.dates("Auction Ended", "Ended", "Sold Date", "Sale Date", "Date"):
        return dated
    # Result cards display a standalone date or put it alongside the outcome and location.
    candidates = (
        [(label.line, inline)]
        if inline
        else [
            (number, part)
            for number, line in e.section.visible()
            if 0 <= number - label.line <= 6 or line.startswith("Ended ")
            for part in line.split(" · ")
        ]
    )
    found = [
        (number, parsed)
        for number, raw in candidates
        if (parsed := event(raw.removeprefix("Ended ")))
    ]
    if len(found) != 1:
        return ()
    number, (day, time) = found[0]
    date_label = Label("auction outcome date", "", number)
    claim = e.claim("event_date", day.isoformat(), date_label)
    return (claim, e.claim("event_time", time, date_label)) if time else (claim,)


def closing_claims(e: Evidence, detail: Evidence | None) -> tuple[Claim, ...]:
    outcomes = _endings(e)
    if (
        detail
        and e.ref.source == "cars_bids"
        and e.allows_usd()
        and (section := detail.section.named("Closed Auction Stats"))
    ):
        outcomes += _endings(Evidence(detail.ref, section), closed_stats=True)
    keys = {(item.amount.field, item.amount.value) for item in outcomes}
    if len(keys) != 1:
        return ()
    item = next((outcome for outcome in outcomes if outcome.dates), outcomes[0])
    field = item.amount.field
    if field == "ask_usd" or (e.ref.source == "classic" and not (item.dates or e.section.link)):
        return ()
    decisions = (
        *(line for _, line in e.section.visible()),
        *(
            label.value
            for label in e.section.labels(
                "Reserve Status",
                "Auction Result",
                "Sale Status",
                "Auction Status",
            )
        ),
    )
    if field == "sold_price_usd" and any(
        decision.casefold().rstrip(".") in {"reserve not met", "reserve was not met", "not sold"}
        for decision in decisions
    ):
        return ()
    state = "sold" if field == "sold_price_usd" else "ended"
    return (
        item.amount,
        *item.dates,
        e.claim("auction_state", state, item.label),
        e.claim("sale_label", item.label.name, item.label),
    )


def running_claims(e: Evidence) -> tuple[Claim, ...]:
    clock: Label | None = None
    if (explicit := e.first("Time Remaining", "Time Left", "Ends In")) and (
        _COUNTDOWN.fullmatch(explicit.value) or _RANGE_CLOCK.fullmatch(explicit.value)
    ):
        clock = explicit
    if clock is None:
        clock = next(
            (
                Label("countdown", match[0], number)
                for number, line in e.section.visible()
                if (match := _COUNTDOWN.search(line))
            ),
            None,
        )
    # BaT labels the active amount High Bid; without a live clock it can also be an ended bid.
    active = (e.ref.source == "bat" and (clock is not None or "/auctions" in e.ref.url)) or (
        e.ref.source == "cars_bids" and e.first("Current Bid") is not None
    )
    bids = e.price("current_bid_usd", "Current Bid", "High Bid") if active else ()
    if not bids and active:
        bids = e.price("current_bid_usd", "Bid")
    if (
        not bids
        and active
        and (labelled := e.first("Bid"))
        and (flat := _FLAT_BID.fullmatch(labelled.value))
        and (amount := e.usd(flat["amount"])) is not None
    ):
        bids = (e.claim("current_bid_usd", amount, labelled, unit="USD", qualifier=labelled.name),)
        clock = Label("auction countdown", flat["clock"], labelled.line)
    if not active or not (bids or clock):
        return ()
    label = clock or Label("active auction card", "", e.section.start)
    countdown = (e.claim("time_remaining", clock.value, clock),) if clock else ()
    return (*bids, *countdown, e.claim("auction_state", "active", label))
