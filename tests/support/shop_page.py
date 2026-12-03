"""Small authored shop pages read with the production representation."""

from datetime import UTC, datetime

from hearth.engine.direct.client import RawResource
from hearth.engine.document.assemble import from_snapshot
from hearth.engine.http_first.extract import layout_free_snapshot
from hearth.models import Document, ScrapeOptions

URL = "https://example-forum.com/items/lamp"
FORM = """<form action="/visitor/challenge"><input type="hidden" name="return">
<button type="submit">Continue</button></form>"""
PROMPT = "<h2>Press the button to proceed.</h2>"


def reading(body: str, status: int = 200, *, url: str = URL) -> Document:
    raw = RawResource(url, url, status, {}, body.encode(), datetime.now(UTC))
    return from_snapshot(layout_free_snapshot(raw), ScrapeOptions())
