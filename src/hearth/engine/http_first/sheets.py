"""The style sheets a plain read applies: the page's own, fetched once per daemon.

A plain response carries no computed style, so a block that a linked sheet hides (hidden
categories, a "retrieved from" footer, download links on a large encyclopedia) was kept and
the reading disagreed with the browser's (docs/DESIGN.md section 5, HTTP first). The sheets
come through the same client as the page itself, so admission, pacing, the private-network
guard and the read's budgets apply to each request.
"""

from __future__ import annotations

import logging
import time
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol

from hearth.engine.http_first.extract import stylesheet_links
from hearth.raw_resource import RawResource
from hearth.reading.request_budget import RequestBudget, current_budget, request_deadline

log = logging.getLogger(__name__)
# Most pages link one to three sheets; the rest are fonts or widgets that hide nothing.
SHEET_BYTES = 1024 * 1024
SHEET_S = 2.0
# A sheet gets a quarter of the time left, and none when that is under this: a plain request
# with time to spare is worth more than a sheet that cannot finish.
_SHARE = 0.25
_MIN_S = 0.5
_REMEMBERED = 256
# A sheet that failed is not asked for again at once: a missing one would cost a request
# and up to SHEET_S on every read of the host.
_RETRY_AFTER_S = 300.0


class SheetClient(Protocol):
    """What of the plain client a sheet needs (`DirectClient.fetch`)."""

    async def fetch(
        self,
        url: str,
        *,
        timeout: float,  # noqa: ASYNC109 - forwarded HTTP transport timeout
        max_bytes: int | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> RawResource: ...


@dataclass(frozen=True, slots=True)
class _Remembered:
    text: str
    until: float | None  # a failed sheet is asked for again after this; None keeps a sheet


class LinkedSheets:
    """The style sheets of the pages read so far, least recently used forgotten first."""

    def __init__(self, size: int = _REMEMBERED) -> None:
        self._size = size
        self._sheets: OrderedDict[str, _Remembered] = OrderedDict()

    async def read(
        self, client: SheetClient, raw: RawResource, deadline: float, *, fetch: bool = True
    ) -> tuple[str, ...]:
        """Text of the page's linked sheets that could be had; a failed sheet is left out.

        Without `fetch` only sheets already known are used: a sheet shares the host's pacing
        with its pages, so fetching it on a read someone waits for holds the page behind it.
        """
        texts: list[str] = []
        for link in stylesheet_links(raw):
            text = self._known(link)
            if text is None and not fetch:
                continue
            if text is None:
                text = await self._fetch(client, link, deadline)
            if text is None:
                break  # no time for this one, so none for the sheets after it
            if text:
                texts.append(text)
        return tuple(texts)

    def _known(self, link: str) -> str | None:
        found = self._sheets.get(link)
        if found is None:
            return None
        if found.until is not None and time.monotonic() >= found.until:
            del self._sheets[link]
            return None
        self._sheets.move_to_end(link)
        return found.text

    def _remember(self, link: str, text: str, *, failed: bool) -> None:
        until = time.monotonic() + _RETRY_AFTER_S if failed else None
        self._sheets[link] = _Remembered(text, until)
        self._sheets.move_to_end(link)
        while len(self._sheets) > self._size:
            self._sheets.popitem(last=False)

    async def _fetch(self, client: SheetClient, link: str, deadline: float) -> str | None:
        """The sheet's text, "" when it is unusable, None when the read has no time for it."""
        seconds = min(SHEET_S, (request_deadline(deadline) - time.monotonic()) * _SHARE)
        if seconds < _MIN_S:
            return None
        budget = current_budget.get()
        try:
            async with RequestBudget(seconds, exclude_queue=bool(budget and budget.exclude_queue)):
                got = await client.fetch(
                    link,
                    timeout=seconds,
                    max_bytes=SHEET_BYTES,
                    headers={"Accept": "text/css,*/*;q=0.1"},
                )
        except Exception as exc:
            # A sheet that is missing, slow, too large or refused only leaves its rules out.
            log.debug("Style sheet not read (%s)", type(exc).__name__)
            self._remember(link, "", failed=True)
            return ""
        usable = got.status == 200 and "css" in got.headers.get("content-type", "").lower()
        text = got.body.decode("utf-8", "replace") if usable else ""
        self._remember(link, text, failed=not usable)
        return text
