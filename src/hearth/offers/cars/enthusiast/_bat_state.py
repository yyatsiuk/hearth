"""Project the completed-auction cards already embedded in a public BaT page."""

import json
import re
from collections.abc import Iterator
from html import unescape
from urllib.parse import urlsplit

from hearth.engine.snapshot.dom import text_content
from hearth.engine.snapshot.page import PageSnapshot, walk
from hearth.models import Document
from hearth.offers.cars.contracts import CarQuery
from hearth.offers.cars.enthusiast._evidence import event
from hearth.offers.cars.privacy import has_contact

_SCRIPT = "bat-theme-auctions-completed-initial-data"
_ASSIGN = re.compile(r"\bvar auctionsCompletedInitialData\s*=\s*")
_RESULT = re.compile(
    r"(Sold for|Bid to) USD \$([\d,]+)\s*<span>\s*on (\d{1,2}/\d{1,2}/\d{4})\s*</span>"
)
_LINK = re.compile(r"https://bringatrailer\.com/listing/[a-z0-9]+(?:-[a-z0-9]+)*/")
# A publisher can prepend modifiers. Keep the verified vehicle identity and automotive suffixes.
_IDENTITY = re.compile(r"\b((?:19|20)\d{2} [A-Za-z0-9][A-Za-z0-9 .+/-]{1,90})\b")
_SUFFIX = re.compile(
    r"(?: [0-9]+(?:\.[0-9]+)?(?:-Liter|-Speed|K-Mile)?| (?:Sedan|Coupe|Convertible|Wagon|"
    r"Manual|Automatic|Competition|Touring|Sport|GTS|GT|CS|CSL|AWD|RWD|Limited|Edition|"
    r"Turbo|Supercharged|Slicktop|Hardtop|Cabriolet|Roadster|Speed|Swap|V[468]))+",
    re.I,
)


class CompletedAuctions(Document):
    """Contains only sanitized cards projected from the original public page."""


def _items(value: object, depth: int = 0) -> Iterator[dict[str, object]]:
    if depth > 4:
        return
    if isinstance(value, list):
        for item in value[:200]:
            yield from _items(item, depth + 1)
    if isinstance(value, dict):
        if {"title", "url", "sold_text"} <= value.keys():
            yield value
        else:
            for child in value.values():
                if isinstance(child, (dict, list)):
                    yield from _items(child, depth + 1)


def _card(q: CarQuery, item: dict[str, object], doc: Document) -> str | None:
    title, link, outcome = (item.get(key) for key in ("title", "url", "sold_text"))
    bid = item.get("current_bid")
    if not (
        isinstance(title, str)
        and isinstance(link, str)
        and isinstance(outcome, str)
        and item.get("currency") == "USD"
        and _LINK.fullmatch(link)
        and (result := _RESULT.fullmatch(outcome))
        and (when := event(result[3]))
        and when[0] <= doc.fetched_at.date()
        and re.fullmatch(r"\d+(?:,\d{3})*", result[2])
        and type(bid) is int
        and int(result[2].replace(",", "")) == bid > 0
        and q.make
        and q.model
    ):
        return None
    title = unescape(title)
    identity = re.search(
        rf"(?<![A-Za-z0-9])((?:19|20)\d{{2}} {re.escape(q.make)} {re.escape(q.model)})(?![\w-])",
        title,
        re.I,
    )
    if identity is None or not _IDENTITY.search(title) or has_contact(title):
        return None
    suffix = title[identity.end() :].strip()
    heading = identity[1] + (" " + suffix if suffix and _SUFFIX.fullmatch(" " + suffix) else "")
    reserve = (
        "\nReserve not met" if result[1] == "Bid to" and item.get("noreserve") is False else ""
    )
    return f"## [{heading}]({link})\n{result[1]} USD ${result[2]} on {result[3]}{reserve}"


def completed_cards(q: CarQuery, doc: Document, snapshot: PageSnapshot) -> Document:
    if (
        q.effective_state != "sold"
        or not doc.ok
        or urlsplit(doc.final_url).hostname != "bringatrailer.com"
    ):
        return doc
    scripts = [
        text_content(node)
        for node in walk(snapshot.root)
        if node.tag == "script" and node.attrs.get("id") == _SCRIPT
    ]
    if (
        len(scripts) != 1
        or len(scripts[0]) > 2_000_000
        or not (match := _ASSIGN.search(scripts[0]))
    ):
        return doc
    try:
        data, _ = json.JSONDecoder().raw_decode(scripts[0][match.end() :])
    except (ValueError, RecursionError):
        return doc
    cards = tuple(dict.fromkeys(card for item in _items(data) if (card := _card(q, item, doc))))
    return (
        CompletedAuctions.model_validate(doc.model_dump() | {"markdown": "\n\n".join(cards)})
        if cards
        else doc
    )
