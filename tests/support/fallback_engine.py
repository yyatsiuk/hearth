"""Synthetic blocked ladder; the production engine still owns fallback and caching."""

import ipaddress
from urllib.parse import urlsplit

from hearth.config import Settings
from hearth.engine.result import ScrapeResult
from hearth.models import ScrapeOptions
from hearth.policy.gate import PolicyGate
from hearth.ports import DocumentCache, Gatekeeper
from tests.support.public_ladder import ScriptedPublicEngine
from tests.support.shop_page import FORM, PROMPT, reading

URL = "https://example-forum.com/blocked"


class FallbackEngine(ScriptedPublicEngine):
    def __init__(self, settings: Settings, *, cache: DocumentCache, gate: Gatekeeper) -> None:
        assert isinstance(gate, PolicyGate), "Fixture requires the production policy gate"
        provider = settings.fallback.firecrawl
        host = urlsplit(provider.api_url).hostname
        assert host and ipaddress.ip_address(host).is_loopback, "Fixture provider must be local"
        assert provider.credentials == "env:HEARTH_TEST_FIRECRAWL_KEY"
        original_resolver = gate._resolver

        async def fixture_resolver(host: str) -> tuple[str, ...]:
            if host == "example-forum.com":
                # Public admission only: read_public never sends a request to this address.
                return ("93.184.216.34",)
            return await original_resolver(host)

        gate._resolver = fixture_resolver
        super().__init__(settings, cache=cache, gate=gate)

    async def read_public(
        self, url: str, options: ScrapeOptions, deadline: float, retry_on_block: bool
    ) -> ScrapeResult:
        assert url == URL, "Synthetic engine only accepts its authored blocked target"
        return ScrapeResult(reading(PROMPT + FORM, url=url))
