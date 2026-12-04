from collections.abc import AsyncIterator

import httpx
import pytest

from hearth.config import PolicySettings, Settings
from hearth.crawl.run import SiteReader
from hearth.models import SearchOptions
from hearth.policy.gate import PolicyGate
from hearth.search.client import SearxngClient


class EncodedStream(httpx.AsyncByteStream):
    def __init__(self) -> None:
        self.read = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        self.read = True
        yield b"not reached: encoded body must be refused before decoding"


@pytest.mark.parametrize("target", ["discovery", "search", "config"])
async def test_encoded_responses_are_refused_before_body_read(target: str) -> None:
    body = EncodedStream()
    headers: list[str] = []

    def transport(request: httpx.Request) -> httpx.Response:
        headers.append(request.headers.get("Accept-Encoding", ""))
        return httpx.Response(200, headers={"Content-Encoding": "zstd"}, stream=body)

    wire = httpx.MockTransport(transport)
    if target == "discovery":
        client = SiteReader(
            gate=PolicyGate(Settings(policy_defaults=PolicySettings(allow_private_hosts=True))),
            transport=wire,
        )
        try:
            assert (
                await client.fetch("https://example.com/sitemap.xml", "https://example.com")
            ).status == 0
        finally:
            await client.close()
    else:
        search = SearxngClient(transport=wire)
        try:
            result = await search.search(
                "q", SearchOptions(engines="a" if target == "search" else None)
            )
            assert not result.results and result.warnings
        finally:
            await search.close()
    assert headers == ["identity"]
    assert not body.read
