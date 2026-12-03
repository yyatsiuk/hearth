"""Discovery files share admission with pages and honor every configured spacing floor."""

import asyncio

import httpx
import pytest

from hearth.config import HostPolicy, PolicySettings, Settings
from hearth.crawl.site_reader import SiteReader
from hearth.policy.gate import PolicyGate


@pytest.mark.parametrize(
    ("ruled", "defaults", "discovery_gap", "page_gap"),
    [
        (False, PolicySettings(), 0, 1.5),
        (True, PolicySettings(), 2.5, 2.5),
        (False, PolicySettings(default_min_interval_s=1), 1, 1.5),
        (False, PolicySettings(default_jitter_s=0.5), 0.5, 1.5),
    ],
)
async def test_only_discovery_uses_shorter_pacing(
    ruled: bool, defaults: PolicySettings, discovery_gap: float, page_gap: float
) -> None:
    now = 0.0
    seen: list[float] = []
    host = "example-forum.com"
    root = f"https://{host}/"

    async def dns(_: str) -> tuple[str, ...]:
        return ("93.184.216.34",)

    async def sleep(seconds: float) -> None:
        nonlocal now
        now += seconds
        await asyncio.sleep(0)

    rules = (HostPolicy(host=host, min_interval_s=2, max_concurrency=1),) if ruled else ()
    gate = PolicyGate(
        Settings(policy=rules, policy_defaults=defaults),
        resolver=dns,
        clock=lambda: now,
        sleep=sleep,
        random=lambda: 1,
    )

    class Peer:
        def get_extra_info(self, name: str) -> tuple[str, int]:
            return ("93.184.216.34", 443)

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(now)
        status = 302 if request.url.path == "/arbitrary-name" else 200
        return httpx.Response(
            status,
            headers={"Location": "/destination"},
            stream=httpx.ByteStream(b"<urlset/>"),
            extensions={"network_stream": Peer()},
        )

    reader = SiteReader(gate=gate, transport=httpx.MockTransport(handle))
    try:
        async with gate.slot(root):
            pass
        await reader.fetch(root + "robots.txt", root)
        await reader.read_sitemap(root + "arbitrary-name", root, seconds=30)
        await reader.fetch(root + "objects.inv", root)
        async with gate.slot(root):
            seen.append(now)
    finally:
        await reader.close()
    assert [end - start for start, end in zip([0.0, *seen[:-1]], seen, strict=True)] == [
        discovery_gap,
        discovery_gap,
        page_gap,
        page_gap,
        page_gap,
    ]
