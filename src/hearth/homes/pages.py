"""Read a search page's own data: JSON scripts, JSON-LD and listing cards."""

import json
import logging
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from hearth.cars.contracts import ReadTarget, Ref, Row
from hearth.engine.snapshot import PageSnapshot, text_content, walk
from hearth.engine.structured_data import ld_documents
from hearth.homes.contracts import HomeQuery
from hearth.models import Document

log = logging.getLogger(__name__)
_CARD = re.compile(r"^- \[(?P<title>[^\]]+)\]\((?P<url>https://[^)\s]+)\)", re.MULTILINE)
_MAX_SCRIPT = 5_000_000


@dataclass(frozen=True)
class Page:
    """The rows one search page gave, the page's own count, and its next page if any."""

    rows: tuple[Row, ...]
    total: int | None = None
    next_url: str | None = None


def _scripts(snapshot: PageSnapshot) -> Iterator[tuple[dict[str, str], str]]:
    for node in walk(snapshot.root):
        if node.tag == "script":
            yield dict(node.attrs), text_content(node)


def json_script(snapshot: PageSnapshot, ident: str) -> Any:
    """The JSON in `<script id=ident>`, such as Next.js page data, or None."""
    for attrs, text in _scripts(snapshot):
        if attrs.get("id") == ident and len(text) < _MAX_SCRIPT:
            try:
                return json.loads(text)
            except ValueError:
                log.warning("Housing page data %s did not parse", ident)
    return None


def assigned_json(snapshot: PageSnapshot, name: str) -> Any:
    """The object a script assigns to `window.<name>`, or None."""
    pattern = re.compile(rf"window\.{re.escape(name)}\s*=\s*")
    for attrs, text in _scripts(snapshot):
        if attrs.get("type") not in (None, "", "text/javascript") or len(text) > _MAX_SCRIPT:
            continue
        if (match := pattern.search(text)) is None:
            continue
        try:
            value, _ = json.JSONDecoder().raw_decode(text, match.end())
        except ValueError:
            log.warning("Housing page state %s did not parse", name)
            return None
        return value
    return None


def ld_items(snapshot: PageSnapshot) -> list[Any]:
    texts = (
        text
        for attrs, text in _scripts(snapshot)
        if attrs.get("type", "").split(";")[0].strip().lower() == "application/ld+json"
    )
    return list(ld_documents(texts))


def cards(markdown: str) -> dict[str, tuple[str, str]]:
    """Listing cards that open with a link line: url -> (link text, the card's lines)."""
    found: dict[str, tuple[str, str]] = {}
    matches = list(_CARD.finditer(markdown))
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(markdown)
        body = markdown[match.end() : min(end, match.end() + 6000)]
        found.setdefault(match["url"], (match["title"].replace("\\|", "|"), body))
    return found


def ref(target: ReadTarget, doc: Document, locator: str) -> Ref:
    return Ref(source=target.source, url=target.url, read_at=doc.fetched_at, locator=locator)


def as_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, (float, Decimal)) and value == int(value):
        return int(value)
    if isinstance(value, str) and re.fullmatch(r"\d{1,9}", value.replace(",", "")):
        return int(value.replace(",", ""))
    return None


def as_decimal(value: object) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    text = str(value).replace(",", "")
    if not re.fullmatch(r"\d{1,9}(?:\.\d{1,2})?", text):
        return None
    return Decimal(text)


def epoch_day(value: object) -> date | None:
    """A date from epoch seconds or milliseconds."""
    if not isinstance(value, (int, float)) or isinstance(value, bool) or value <= 0:
        return None
    seconds = value / 1000 if value > 10_000_000_000 else value
    try:
        return datetime.fromtimestamp(seconds, UTC).date()
    except (OverflowError, OSError, ValueError):
        return None


def iso_day(value: object) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def size_range(low: object, high: object) -> tuple[int, int] | None:
    """A square-feet range; sentinel values such as -1 or 2**63 mean not stated."""
    values = [v for v in (as_int(low), as_int(high)) if v is not None and 100 <= v <= 50_000]
    if not values:
        return None
    return min(values), max(values)


def bed_range(low: object, high: object) -> tuple[int, int] | None:
    values = [v for v in (as_int(low), as_int(high)) if v is not None and 0 <= v <= 20]
    return (min(values), max(values)) if values else None


def bath_range(low: object, high: object) -> tuple[Decimal, Decimal] | None:
    values = [v for v in (as_decimal(low), as_decimal(high)) if v is not None and v <= 20]
    return (min(values), max(values)) if values else None


def price_field(q: HomeQuery) -> str:
    if q.kind == "rent":
        return "rent_usd"
    return "sold_usd" if q.sold else "ask_usd"
