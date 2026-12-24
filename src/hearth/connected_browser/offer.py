"""Tell the person, where it helps, that hearth can read through their own Chrome.

Some sites refuse hearth's own browser and open in the person's Chrome: of 60 shop questions
Playwright read 12 with its own browser and 44 through a person's Chrome (benchmark 3,
2026-12-14). The reply for such a page names the one command that turns that on. The person
decides: nothing here turns it on, and the line says so to the agent that passes it on.
"""

import asyncio
import sys
import time
from collections.abc import Callable, Sequence
from typing import Literal
from urllib.parse import urlsplit

from hearth.config.daemon_paths import paths
from hearth.connected_browser.after_check import refused_here
from hearth.connected_browser.install import chrome_directories, installation_state
from hearth.connected_browser.service import ConnectedBrowser
from hearth.connected_browser.status import decided
from hearth.models import Document
from hearth.output.document.own_chrome import OFFER
from hearth.request_context import client_session
from hearth.text.links import clean_url

# A command-line call names no session: it hears of a site again after this long.
_NO_SESSION_S = 1_800.0
_REMEMBERED = 512


class ChromeOffer:
    """The offers one daemon made. In memory only: a restart forgets them."""

    def __init__(
        self, browser: ConnectedBrowser, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._browser = browser
        self._clock = clock
        self._told: dict[tuple[int | None, str], float] = {}

    async def noted(self, document: Document, url: str, source: Literal["cli", "mcp"]) -> Document:
        """The reply's document, marked when it should carry the offer."""
        kind = refused_here(document)
        if kind is None or not self._undecided(source):
            return document
        address = clean_url(url)
        host = (urlsplit(address).hostname or "").removeprefix("www.") if address else ""
        settings = self._browser.gate.settings
        if (
            not address
            or not host
            or self._heard(host)
            or settings.connected_any_site.protected(urlsplit(address).hostname or "")
        ):
            return document
        admission = await self._browser.gate.allows_connected(address)
        if not admission.allowed or not admission.retry_on_block:
            return document
        if not await asyncio.to_thread(_can_be_turned_on):
            return document
        # Asked again: another page of this site may have been answered during the wait.
        if self._heard(host):
            return document
        self._remember(host)
        return document.model_copy(update={"meta": {**document.meta, OFFER: kind}})

    async def first_noted(
        self, documents: tuple[Document, ...], urls: Sequence[str], source: Literal["cli", "mcp"]
    ) -> tuple[Document, ...]:
        """The pages of one reply, with the offer on at most one of them."""
        for i, (document, url) in enumerate(zip(documents, urls, strict=False)):
            if (noted := await self.noted(document, url, source)) is not document:
                return (*documents[:i], noted, *documents[i + 1 :])
        return documents

    def _undecided(self, source: Literal["cli", "mcp"]) -> bool:
        """Whether the person has neither connected a Chrome nor decided against it."""
        settings = self._browser.gate.settings
        return not (
            decided(settings)
            or (source == "mcp" and "allow_mcp" in settings.connected_browser.model_fields_set)
            or self._browser.status().get("connected")
        )

    def _heard(self, host: str) -> bool:
        session = client_session.get()
        told = self._told.get((session, host))
        return told is not None and (session is not None or self._clock() - told < _NO_SESSION_S)

    def _remember(self, host: str) -> None:
        told = {**self._told, (client_session.get(), host): self._clock()}
        self._told = dict(list(told.items())[-_REMEMBERED:])


def _can_be_turned_on() -> bool:
    return (
        sys.platform in {"darwin", "linux"}
        and bool(chrome_directories())
        and installation_state(paths()) != "staged"
    )
