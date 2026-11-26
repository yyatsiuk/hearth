"""What a source parser is given and gives back, and the small readers they share."""

import html
import json
import logging
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

from hearth.cars.contracts import ReadTarget, Ref
from hearth.engine.snapshot import PageSnapshot, text_content, walk
from hearth.jobs.contracts import Posting
from hearth.models import Document

log = logging.getLogger(__name__)
_TEXT_CAP = 1500
_MAX_SCRIPT = 5_000_000
_FLIGHT = re.compile(r'self\.__next_f\.push\(\[1,("(?:[^"\\]|\\.)*")\]\)', re.S)
_TAGS = re.compile(r"<[^>]+>")
# Descriptions can name a recruiter's e-mail or phone; neither is ever kept.
_CONTACT = re.compile(r"\S+@\S+|\+?\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}")


@dataclass(frozen=True)
class Page:
    """One read the parsers see: where it was asked, what came back, its snapshot."""

    target: ReadTarget
    doc: Document
    snapshot: PageSnapshot | None = None


@dataclass(frozen=True)
class Found:
    """The postings one page gave, the count the source states, and its next page."""

    rows: tuple[Posting, ...]
    total: int | None = None
    next_url: str | None = None
    # Rows a full page holds; a page with fewer is the last one.
    page_size: int | None = None


def ref(page: Page, locator: str) -> Ref:
    return Ref(
        source=page.target.source,
        url=page.target.url,
        read_at=page.doc.fetched_at,
        locator=locator[:120] or page.target.source,
    )


def plain(value: object, cap: int = _TEXT_CAP) -> str:
    """Visible words of an HTML or text field, cut to the cap; never shown in a reply."""
    if not isinstance(value, str):
        return ""
    text = _CONTACT.sub(" ", html.unescape(_TAGS.sub(" ", value)))
    return " ".join(text.split())[:cap]


def scripts(snapshot: PageSnapshot | None) -> Iterator[tuple[dict[str, str], str]]:
    if snapshot is None:
        return
    for node in walk(snapshot.root):
        if node.tag == "script":
            text = text_content(node)
            if len(text) <= _MAX_SCRIPT:
                yield dict(node.attrs), text


def json_body(page: Page) -> Any:
    """A JSON feed's value; the reader keeps a JSON response's text as the Markdown."""
    try:
        return json.loads(page.doc.markdown)
    except ValueError:
        log.warning("Job feed %s was not JSON", page.target.source)
        return None


def flight(snapshot: PageSnapshot | None) -> str:
    """The text a Next.js app streams into `self.__next_f.push([1, "..."])` scripts."""
    parts: list[str] = []
    for _, text in scripts(snapshot):
        if "self.__next_f.push" in text:
            parts.extend(json.loads(chunk) for chunk in _FLIGHT.findall(text))
    return "".join(parts)


def value_after(text: str, marker: str) -> Any:
    """The JSON value that follows `marker` in a larger text, or None."""
    start = text.find(marker)
    if start < 0:
        return None
    try:
        value, _ = json.JSONDecoder().raw_decode(text, start + len(marker))
    except ValueError:
        return None
    return value


def from_millis(value: object) -> date | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        return datetime.fromtimestamp(value / 1000, UTC).date()
    return None


def from_iso(value: object) -> date | None:
    if not isinstance(value, str) or len(value) < 10:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def from_us(value: str) -> date | None:
    """A date written MM/DD/YYYY."""
    try:
        return datetime.strptime(value, "%m/%d/%Y").replace(tzinfo=UTC).date()
    except ValueError:
        return None


def count(text: str | None) -> int | None:
    """The first whole number in a heading such as "1 - 25 of 170" or "2,375 jobs"."""
    match = re.search(r"\d[\d,]*", text or "")
    return int(match[0].replace(",", "")) if match else None
