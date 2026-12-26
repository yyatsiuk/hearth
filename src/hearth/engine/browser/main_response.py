"""The page's own response as Chrome received it, handed on while the page is still loading.

docs/DESIGN.md section 5, HTTP first, Read from the first response. Chrome keeps the bytes of the
document it navigated to; once they are all there, a reader that asked for them
(`take_main_response`) gets them. Nothing is asked of the site and the page loads on.
"""

from __future__ import annotations

import asyncio
import base64
import logging
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urldefrag

from playwright.async_api import CDPSession, Error

from hearth.egress.browser_errors import browser_error_label
from hearth.models import Document
from hearth.raw_resource import RawResource

log = logging.getLogger(__name__)
# These describe the bytes on the wire; Chrome gives them unpacked.
_WIRE = {"content-encoding", "content-length", "transfer-encoding"}


@dataclass(frozen=True, slots=True)
class MainResponse:
    raw: RawResource
    # Tells the host's pacing how the read ended when the page is given up for this response.
    observe: Callable[[Document], None]


# Set around the one browser read that may be answered so (http_first/first_response.py).
take_main_response: ContextVar[Callable[[MainResponse], None] | None] = ContextVar(
    "hearth_take_main_response", default=None
)


def _raw(url: str, response: dict[str, Any], reply: dict[str, Any]) -> RawResource:
    """Chrome gives text already decoded, so the declared charset is replaced by the real one."""
    headers = {k: str(v) for k, v in response.get("headers", {}).items() if k.lower() not in _WIRE}
    if reply.get("base64Encoded"):
        body = base64.b64decode(reply["body"])
    else:
        body = reply["body"].encode("utf-8", "replace")
        kind = next((v for k, v in headers.items() if k.lower() == "content-type"), "")
        # A response without a type stays without one: the checks refuse it.
        media = kind.partition(";")[0].strip()
        headers = {k: v for k, v in headers.items() if k.lower() != "content-type"}
        if media:
            headers["content-type"] = f"{media}; charset=utf-8"
    fragment = urldefrag(url).fragment
    final = response["url"]
    if fragment and "#" not in final:
        final = f"{final}#{fragment}"  # as the address Chrome shows
    return RawResource(url, final, int(response["status"]), headers, body, datetime.now(UTC))


class MainResponses:
    """Watches one tab for the document responses of its main frame."""

    def __init__(
        self,
        session: CDPSession,
        frame: str,
        url: str,
        take: Callable[[MainResponse], None],
        *,
        sound: Callable[[], bool],
        observe: Callable[[Document], None],
        tasks: set[asyncio.Task[None]],
    ) -> None:
        self._session, self._frame, self._url, self._take = session, frame, url, take
        self._sound, self._observe, self._tasks = sound, observe, tasks
        self._arriving: dict[str, dict[str, Any]] = {}
        session.on("Network.responseReceived", self._received)
        session.on("Network.loadingFinished", self._finished)

    def _received(self, event: dict[str, Any]) -> None:
        main = event.get("type") == "Document" and event.get("frameId") == self._frame
        # Only a whole answer can be read; Chrome alone deals with every other one.
        if main and event["response"].get("status") == 200:
            self._arriving[event["requestId"]] = event["response"]

    def _finished(self, event: dict[str, Any]) -> None:
        if (response := self._arriving.pop(event["requestId"], None)) is not None:
            task = asyncio.create_task(self._hand_on(event["requestId"], response))
            self._tasks.add(task)  # joined when the tab closes
            task.add_done_callback(self._tasks.discard)

    async def _hand_on(self, request: str, response: dict[str, Any]) -> None:
        try:
            reply = await self._session.send("Network.getResponseBody", {"requestId": request})
        except Error as error:
            # A page that went on to another address keeps no bytes; Chrome reads what is there.
            label = browser_error_label(error)
            log.debug("Main response not kept (%s)", label)
            return
        if self._sound():
            self._take(MainResponse(_raw(self._url, response, reply), self._observe))
