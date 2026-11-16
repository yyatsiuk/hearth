"""Synthetic blocked ladder; the production engine still owns fallback and caching."""

import ipaddress
from datetime import UTC, datetime
from urllib.parse import urlsplit

from hearth.config import Settings
from hearth.engine import Engine
from hearth.engine.router import ScrapeResult
from hearth.models import BlockInfo, Document, ScrapeOptions
from hearth.policy import PolicyGate
from hearth.ports import DocumentCache, Gatekeeper

URL = "https://example-forum.com/blocked"


class FallbackEngine(Engine):
    def __init__(self, settings: Settings, *, cache: DocumentCache, gate: Gatekeeper) -> None:
        assert isinstance(gate, PolicyGate), "Fixture requires the production policy gate"
        provider = settings.fallback.firecrawl
        host = urlsplit(provider.api_url).hostname
        assert host and ipaddress.ip_address(host).is_loopback, "Fixture provider must be local"
        assert provider.credentials == "env:HEARTH_TEST_FIRECRAWL_KEY"
        original_resolver = gate._resolver

        async def fixture_resolver(host: str) -> tuple[str, ...]:
            if host == "example-forum.com":
                # Public admission only: _ladder never sends a request to this address.
                return ("93.184.216.34",)
            return await original_resolver(host)

        gate._resolver = fixture_resolver
        super().__init__(settings, cache=cache, gate=gate)

    async def _ladder(
        self, url: str, options: ScrapeOptions, deadline: float, retry_on_block: bool
    ) -> ScrapeResult:
        assert url == URL, "Synthetic engine only accepts its authored blocked target"
        return ScrapeResult(
            Document(
                url=url,
                final_url=url,
                status="blocked",
                http_status=403,
                block=BlockInfo(
                    kind="http_403",
                    evidence="Synthetic target returned HTTP 403",
                    suggestion="Use your own browser.",
                ),
                fetched_at=datetime.now(UTC),
            )
        )
