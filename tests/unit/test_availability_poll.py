"""A completed poll and its displayed cards can precede the progress announcement."""

import asyncio
import json
import time
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any, cast
from urllib.parse import urlsplit

from playwright.async_api import CDPSession

from hearth.engine.snapshot.model import Node, PageSnapshot, Rect
from hearth.models import Document
from hearth.offers.availability import Lookup, render_lookup
from hearth.offers.availability.responses import OfferResponses
from hearth.offers.availability.result import rate_limited
from tests.unit.test_availability_kayak import flight_card, flight_poll

ENDPOINT = "https://www.kayak.com/i/api/search/dynamic/flights/poll"


class Recorded:
    def __init__(self, bodies: dict[str, dict[str, Any]]) -> None:
        self.bodies = bodies
        self.reads: list[str] = []

    def on(self, *args: object) -> None:
        pass

    async def send(self, method: str, args: dict[str, str]) -> dict[str, object]:
        assert method == "Network.getResponseBody"
        key = args["requestId"]
        self.reads.append(key)
        return {"body": json.dumps(self.bodies[key]), "base64Encoded": False}


def received(reader: OfferResponses, key: str, status: int = 200) -> None:
    reader.response(
        {
            "requestId": key,
            "type": "XHR",
            "response": {"url": ENDPOINT, "status": status, "mimeType": "application/json"},
        }
    )
    reader.finished({"requestId": key, "encodedDataLength": 1200})


def painted(node: Node) -> Node:
    return replace(node, rect=Rect(0, 0, 50, 20), children=tuple(painted(n) for n in node.children))


async def test_newest_complete_poll_must_agree_with_a_painted_price_and_legs() -> None:
    trip = Lookup(kind="flight", origin="SFO", destination="JFK", start="2027-01-15")
    path = urlsplit(trip.url).path
    complete = flight_poll(path)
    recorded = Recorded(
        {
            "old": complete | {"results": []},
            "new": complete,
            "broken": complete | {"searchUrl": {"url": "https://[bad"}},
        }
    )
    reader = OfferResponses(cast(CDPSession, recorded), ENDPOINT, "flights")
    received(reader, "old")
    received(reader, "broken")
    async with asyncio.timeout(1):
        assert await reader.wait_for_flight_poll(trip.url)
    received(reader, "new")
    card = painted(flight_card(path + "/details/sample", 150, 1))
    alert = Node("div", {"id": "hiddenAlertContainer"}, text="25% complete.")
    doc = Document(
        url=trip.url,
        final_url=trip.url,
        fetched_at=datetime(2026, 12, 2, tzinfo=UTC),
        status="ok",
        links=(trip.url,),
        markdown="25% complete.",
        meta={"travel_pending": "true"},
    )
    for candidate, wanted in [
        (card, True),
        (Node("div", {"aria-hidden": "true"}, children=(card,)), False),
    ]:
        snapshot = PageSnapshot(trip.url, trip.url, Node("main", children=(alert, candidate)))
        # Each read has its own observer; exercise both renderings against the same final poll.
        if not wanted:
            reader = OfferResponses(cast(CDPSession, recorded), ENDPOINT, "flights")
            received(reader, "new")
        out = render_lookup(trip, await reader.enrich(doc, snapshot, time.monotonic() + 2))
        assert ("- 150" in out) == wanted
        assert ("Offer page:" in out) == wanted
    assert recorded.reads[:3] == ["broken", "old", "new"]
    changed = flight_poll(path)
    changed["results"][0]["bookingOptions"][0]["displayPrice"]["price"] = 180
    recorded = Recorded({"first": complete, "latest": changed})
    reader = OfferResponses(cast(CDPSession, recorded), ENDPOINT, "flights")
    received(reader, "first")
    assert await reader.wait_for_flight_poll(trip.url)
    received(reader, "latest")
    snapshot = PageSnapshot(trip.url, trip.url, Node("main", children=(alert, card)))
    out = render_lookup(trip, await reader.enrich(doc, snapshot, time.monotonic() + 2))
    assert "- 150" not in out and "Partial page" in out


async def test_rate_limited_poll_on_an_http_200_page_is_a_source_rate_limit() -> None:
    trip = Lookup(kind="flight", origin="AAA", destination="BBB", start="2027-01-15")
    reader = OfferResponses(cast(CDPSession, Recorded({})), ENDPOINT, "flights")
    received(reader, "rate-limited", 429)
    async with asyncio.timeout(1):
        assert not await reader.wait_for_flight_poll(trip.url)
    doc = Document(
        url=trip.url,
        final_url=trip.url,
        status="ok",
        http_status=200,
        fetched_at=datetime(2026, 12, 2, tzinfo=UTC),
    )
    result = await reader.enrich(
        doc, PageSnapshot(trip.url, trip.url, Node("main")), time.monotonic() + 1
    )
    assert result.http_status == 200 and rate_limited(result)
    assert "Rate limited" in render_lookup(trip, result)
