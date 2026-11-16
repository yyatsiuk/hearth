"""Explicit network-free test doubles. Production always uses PolicyGate and SQLiteCache."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from hearth.models import Document, ScrapeOptions
from hearth.ports import Admission


class NullCache:
    async def get(self, url: str, options: ScrapeOptions) -> Document | None:
        return None

    async def put(self, url: str, options: ScrapeOptions, document: Document) -> None:
        return None


class SchemeGate:
    def address_allowed(self, ip: str) -> bool:
        # Unit tests supply synthetic transports; production never uses this gate.
        return True

    async def allows(self, url: str) -> Admission:
        try:
            parsed = urlsplit(url)
            allowed = parsed.scheme in {"http", "https"} and bool(parsed.hostname)
        except ValueError:
            allowed = False
        return Admission(
            allowed=allowed, reason=None if allowed else "Only HTTP(S) URLs are allowed"
        )

    @asynccontextmanager
    async def slot(self, url: str) -> AsyncIterator[Admission]:
        yield await self.allows(url)
