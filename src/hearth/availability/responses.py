"""Read bounded, already-completed offer responses from the ordinary public page's CDP session."""

import asyncio
import base64
import binascii
import json
import logging
import time
from collections import deque
from typing import Any
from urllib.parse import urlsplit

from playwright.async_api import CDPSession, Error

from hearth.availability.rail import rail_state
from hearth.engine.snapshot import PageSnapshot
from hearth.models import Document

log = logging.getLogger(__name__)


class OfferResponses:
    def __init__(self, session: CDPSession) -> None:
        self.session = session
        self.pending: set[str] = set()
        self.completed: deque[str] = deque(maxlen=6)
        session.on("Network.responseReceived", self.response)
        session.on("Network.loadingFinished", self.finished)

    @classmethod
    def observe(cls, session: CDPSession | None, url: str) -> "OfferResponses | None":
        u = urlsplit(url)
        if session and (u.scheme, u.netloc, u.path) == (
            "https",
            "www.eurostar.com",
            "/search/uk-en",
        ):
            return cls(session)
        return None

    def response(self, event: dict[str, Any]) -> None:
        response = event["response"]
        if (
            response["url"] == "https://site-api.eurostar.com/gateway"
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
        if not doc.ok or not self.completed or urlsplit(doc.final_url).netloc != "www.eurostar.com":
            return doc
        try:
            async with asyncio.timeout(min(2.0, max(0.0, deadline - time.monotonic()))):
                for key in reversed(self.completed.copy()):
                    try:
                        raw = await self.session.send("Network.getResponseBody", {"requestId": key})
                        body = raw["body"]
                        if len(body) > 2_000_000:
                            continue
                        data = json.loads(base64.b64decode(body) if raw["base64Encoded"] else body)
                        state = rail_state(snapshot.root, data)
                    except (Error, ValueError, RecursionError, binascii.Error):
                        log.debug("Public fare response unreadable", exc_info=True)
                        continue
                    if state:
                        return doc.model_copy(update={"meta": doc.meta | {"travel_rail": state}})
        except TimeoutError:
            log.debug("Public fare response exceeded the read deadline")
        return doc
