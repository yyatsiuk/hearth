"""Routing defaults affect cache reuse and remain visible on expected failures."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from hearth.config import Settings
from hearth.engine.result import ScrapeResult
from hearth.models import Document, ScrapeOptions
from hearth.policy.gate import PolicyGate
from hearth.request_context import request_scope
from tests.support.public_ladder import ScriptedPublicEngine


async def public_dns(host: str) -> tuple[str, ...]:
    return ("93.184.216.34",)


class Reader(ScriptedPublicEngine):
    calls = 0

    async def read_public(
        self, url: str, options: ScrapeOptions, deadline: float, retry_on_block: bool
    ) -> ScrapeResult:
        self.calls += 1
        return ScrapeResult(
            Document(
                url=url,
                final_url=url,
                status="ok",
                markdown=f"body {self.calls}",
                fetched_at=datetime.now(UTC),
            )
        )


async def test_cache_is_partitioned_by_job_routing_and_keeps_original_route(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    settings = Settings(egress={"nord": {"proxy": "http://127.0.0.1:9"}}, routing={"batch": "nord"})
    async with Reader(settings, gate=PolicyGate(settings, resolver=public_dns)) as reader:
        with request_scope("batch"):
            first = await reader.scrape("https://example-forum.com/article")
            cached = await reader.scrape("https://example-forum.com/article")
        ordinary = await reader.scrape("https://example-forum.com/article")
    assert first.diagnostics.egress == cached.diagnostics.egress == "nord"
    assert cached.cached and cached.markdown == first.markdown
    assert not ordinary.cached and ordinary.diagnostics.egress == "direct"
    assert ordinary.markdown != first.markdown and reader.calls == 2
