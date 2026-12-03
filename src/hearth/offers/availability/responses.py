"""Read bounded, already-completed offer responses from the ordinary public page's CDP session."""

import asyncio
import base64
import json
import logging
import re
import time
from collections import deque
from typing import Any, Literal
from urllib.parse import urlsplit

from playwright.async_api import CDPSession, Error

from hearth.engine.snapshot.model import PageSnapshot
from hearth.models import Document
from hearth.offers.availability.cars import car_state
from hearth.offers.availability.dom import text_content, walk
from hearth.offers.availability.flex_calendar import poll_grid
from hearth.offers.availability.flight_state import completed_search, flight_state
from hearth.offers.availability.rail import rail_state

log = logging.getLogger(__name__)


_FLIGHT_PATH = re.compile(
    r"/flights/[A-Z]{3}-[A-Z]{3}/\d{4}-\d{2}-\d{2}(?:/\d{4}-\d{2}-\d{2}|-flexible-3days)?"
)


class OfferResponses:
    def __init__(
        self, session: CDPSession, endpoint: str, kind: Literal["cars", "flights", "rail"]
    ) -> None:
        self.endpoint = endpoint
        self.kind = kind
        self.session = session
        self.pending: set[str] = set()
        self.completed: deque[str] = deque(maxlen=6)
        self.arrived = asyncio.Event()
        self.final_poll: tuple[str, object] | None = None
        self.read_ids: set[str] = set()
        self.rate_limited = False
        session.on("Network.responseReceived", self.response)
        session.on("Network.loadingFinished", self.finished)

    @classmethod
    def observe(cls, session: CDPSession | None, url: str) -> "OfferResponses | None":
        u = urlsplit(url)
        if not session or u.scheme != "https":
            return None
        if u.netloc == "www.eurostar.com" and u.path == "/search/uk-en":
            return cls(session, "https://site-api.eurostar.com/gateway", "rail")
        if u.netloc == "www.kayak.com":
            if u.path.startswith("/cars/"):
                return cls(session, "https://www.kayak.com/i/api/search/v1/cars/poll", "cars")
            if _FLIGHT_PATH.fullmatch(u.path):
                return cls(
                    session, "https://www.kayak.com/i/api/search/dynamic/flights/poll", "flights"
                )
        return None

    def response(self, event: dict[str, Any]) -> None:
        response = event["response"]
        if response["url"] != self.endpoint or event.get("type") not in {"Fetch", "XHR"}:
            return
        if response["status"] == 429:
            self.rate_limited = True
            self.arrived.set()
        if (
            response["status"] == 200
            and "application/json" in response.get("mimeType", "")
            and len(self.pending) < 12
        ):
            self.pending.add(event["requestId"])

    def finished(self, event: dict[str, Any]) -> None:
        key = event["requestId"]
        if key in self.pending:
            self.pending.remove(key)
            if 0 < event.get("encodedDataLength", 0) <= 1_500_000:
                self.completed.append(key)
                self.arrived.set()

    async def _body(self, key: str) -> object:
        if key in self.read_ids or len(self.read_ids) >= 6:
            return None
        self.read_ids.add(key)
        try:
            raw = await self.session.send("Network.getResponseBody", {"requestId": key})
            body = raw["body"]
            if len(body) <= 8_000_000:
                return await asyncio.to_thread(_decode, body, raw["base64Encoded"])
        except (Error, ValueError, RecursionError):
            log.debug("Public fare response unreadable", exc_info=True)
        return None

    async def wait_for_flight_poll(self, url: str) -> bool:
        # Reserve two of the six body reads for newer responses at snapshot time.
        while not self.rate_limited:
            self.arrived.clear()
            for key in reversed(self.completed.copy()):
                if len(self.read_ids) < 4 and key not in self.read_ids:
                    data = await self._body(key)
                    if completed_search(data, url):
                        self.final_poll = key, data
                        return True
            await self.arrived.wait()
        return False

    async def enrich(self, doc: Document, snapshot: PageSnapshot, deadline: float) -> Document:
        if urlsplit(doc.final_url).netloc != urlsplit(doc.url).netloc:
            return doc
        if self.rate_limited:
            return doc.model_copy(update={"meta": doc.meta | {"travel_poll_status": "429"}})
        if not doc.ok or not self.completed:
            return doc
        try:
            async with asyncio.timeout(min(2.0, max(0.0, deadline - time.monotonic()))):
                for key in reversed(self.completed.copy()):
                    data = (
                        self.final_poll[1]
                        if self.final_poll and key == self.final_poll[0]
                        else await self._body(key)
                    )
                    if data is None:
                        continue
                    try:
                        projected = await asyncio.to_thread(self._project, doc, snapshot, data)
                    except (ValueError, RecursionError):
                        log.debug("Public fare response could not be projected", exc_info=True)
                        continue
                    # A newer complete poll supersedes older prices even when none match the DOM.
                    if projected is not doc or (
                        self.kind == "flights" and completed_search(data, snapshot.final_url)
                    ):
                        return projected
        except TimeoutError:
            log.debug("Public fare response exceeded the read deadline")
        return doc

    def _project(self, doc: Document, snapshot: PageSnapshot, data: object) -> Document:
        stale_alert = self.kind == "flights" and any(
            n.attrs.get("id") == "hiddenAlertContainer"
            and re.fullmatch(r"\d{1,2}% complete\.?", text_content(n).strip(), re.I)
            for n in walk(snapshot.root)
        )
        field = f"travel_{self.kind}"
        if self.kind == "flights" and urlsplit(snapshot.final_url).path.endswith("-flexible-3days"):
            state = poll_grid(snapshot.root, snapshot.final_url, data)
            field = "travel_flex_calendar"
        elif self.kind == "flights":
            state = flight_state(snapshot.root, data, snapshot.final_url, painted_only=stale_alert)
        elif self.kind == "cars":
            state = car_state(snapshot.root, data, snapshot.final_url)
        else:
            state = rail_state(snapshot.root, data)
        if not state:
            return doc
        extra = {field: state}
        if stale_alert:
            # Only rows corroborated by the final poll can override the stale page indicator.
            extra["travel_poll_only"] = "true"
        return doc.model_copy(update={"meta": doc.meta | extra})


def _decode(body: str, encoded: bool) -> object:
    return json.loads(base64.b64decode(body) if encoded else body)
