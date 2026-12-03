"""Synthetic job pages and postings, shaped like each source's own data (no captured pages)."""

import json
from datetime import UTC, date, datetime

from hearth.engine.snapshot.model import Node, PageSnapshot
from hearth.models import Document
from hearth.offers.cars.contracts import ReadTarget, Ref
from hearth.offers.jobs.contracts import JobQuery, Pay, Posting
from hearth.offers.jobs.pages import Page
from hearth.offers.jobs.places import destination
from hearth.offers.jobs.text import slug

STAMP = datetime(2026, 11, 26, 12, tzinfo=UTC)
TODAY = date(2026, 11, 26)


def snapshot(url: str, *scripts: tuple[dict[str, str], str]) -> PageSnapshot:
    nodes = tuple(
        Node("script", attrs=attrs, children=(Node("#text", text=body),)) for attrs, body in scripts
    )
    return PageSnapshot(url, url, Node("html", children=nodes), captured_at=STAMP)


def page(
    source: str,
    url: str,
    *,
    markdown: str = "",
    title: str = "",
    scripts: tuple[tuple[dict[str, str], str], ...] = (),
    data: object = None,
) -> Page:
    body = json.dumps(data) if data is not None else markdown
    doc = Document(
        url=url,
        final_url=url,
        fetched_at=STAMP,
        status="ok",
        markdown=body,
        title=title,
        content_type="json" if data is not None else "html",
    )
    snap = snapshot(url, *scripts) if data is None else None
    return Page(ReadTarget(source=source, url=url, role="inventory"), doc, snap)


def query(
    text: str = "senior backend engineer", where: str | None = None, **fields: object
) -> JobQuery:
    place = destination(where) if where else None
    return JobQuery.model_validate({"query": text, "place": place, **fields})


def posting(source: str, title: str, employer: str, place: str, **fields: object) -> Posting:
    host = f"www.{slug(source)}.com"
    url = f"https://{host}/job/{slug(title)}-{slug(employer)}-{slug(place)}"
    ref = Ref(source=source, url=f"https://{host}/search", read_at=STAMP, locator="card")
    values = {"source": source, "title": title, "employer": employer, "place": place, **fields}
    return Posting.model_validate({"url": url, "ref": ref, **values})


def pay(low: int, high: int, period: str = "year") -> Pay:
    return Pay(text=f"${low:,} - ${high:,} a {period}", low=low, high=high, period=period)


def mosaic(*results: dict[str, object]) -> tuple[dict[str, str], str]:
    cards = {"metaData": {"mosaicProviderJobCardsModel": {"results": list(results)}}}
    body = (
        'window.mosaic.providerData={};\nwindow.mosaic.providerData["mosaic-provider-jobcards"]='
        f'{json.dumps(cards)};\nwindow.x={{"totalJobCount":120}};'
    )
    return {"id": "mosaic-data", "type": "text/javascript"}, body
