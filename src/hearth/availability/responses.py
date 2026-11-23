"""Read bounded, already-completed offer responses from the ordinary public page's CDP session."""

import asyncio
import base64
import json
import logging
import time
from collections import deque
from typing import Any, Literal
from urllib.parse import urlsplit

from playwright.async_api import CDPSession, Error

from hearth.availability.cars import car_state
from hearth.availability.flight_state import flight_state
from hearth.availability.rail import rail_state
from hearth.engine.snapshot import PageSnapshot
from hearth.models import Document

log = logging.getLogger(__name__)


class OfferResponses:
    def __init__(
        self, session: CDPSession, endpoint: str, kind: Literal["cars", "flights", "rail"]
    ) -> None:
        self.endpoint = endpoint
        self.kind = kind
        self.session = session
        self.pending: set[str] = set()
        self.completed: deque[str] = deque(maxlen=6)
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
            if u.path.startswith("/flights/"):
                return cls(
                    session, "https://www.kayak.com/i/api/search/dynamic/flights/poll", "flights"
                )
        return None

    def response(self, event: dict[str, Any]) -> None:
        response = event["response"]
        if (
            response["url"] == self.endpoint
            and response["status"] == 200
            and event.get("type") in {"Fetch", "XHR"}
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

    async def enrich(self, doc: Document, snapshot: PageSnapshot, deadline: float) -> Document:
        if (
            not doc.ok
            or not self.completed
            or urlsplit(doc.final_url).netloc != urlsplit(doc.url).netloc
        ):
            return doc
        try:
            async with asyncio.timeout(min(2.0, max(0.0, deadline - time.monotonic()))):
                for key in reversed(self.completed.copy()):
                    try:
                        raw = await self.session.send("Network.getResponseBody", {"requestId": key})
                        body = raw["body"]
                        if len(body) > 8_000_000:
                            continue
                        state = await asyncio.to_thread(
                            self._project, snapshot, body, raw["base64Encoded"]
                        )
                    except (Error, ValueError, RecursionError):
                        log.debug("Public fare response unreadable", exc_info=True)
                        continue
                    if state:
                        return doc.model_copy(
                            update={"meta": doc.meta | {f"travel_{self.kind}": state}}
                        )
        except TimeoutError:
            log.debug("Public fare response exceeded the read deadline")
        return doc

    def _project(self, snapshot: PageSnapshot, body: str, encoded: bool) -> str:
        data = json.loads(base64.b64decode(body) if encoded else body)
        if self.kind == "flights":
            return flight_state(snapshot.root, data, snapshot.final_url)
        if self.kind == "cars":
            return car_state(snapshot.root, data, snapshot.final_url)
        return rail_state(snapshot.root, data)
