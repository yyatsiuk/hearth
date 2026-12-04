import asyncio
import base64
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from hearth.cache.store import SQLiteCache
from hearth.engine import Engine
from hearth.engine.direct.client import DirectClient
from hearth.engine.result import ScrapeResult
from hearth.models import Document, ScrapeOptions
from tests.support.browser_read import install_browser_read
from tests.support.engine_defaults import SchemeGate


@pytest.mark.parametrize("failure", [RuntimeError("Chrome launch failed"), KeyError("documents")])
async def test_engine_machinery_failure_is_an_error_document(
    failure: Exception, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with Engine(gate=SchemeGate()) as engine:

        async def launch() -> None:
            raise failure

        monkeypatch.setattr(engine.browser, "_launch", launch)
        result = await engine.scrape("https://example.com/page")
    assert result.status == "error"
    assert result.error and str(failure) in result.error


async def test_engine_cancellation_propagates(monkeypatch: pytest.MonkeyPatch) -> None:
    async with Engine(gate=SchemeGate()) as engine:

        async def launch() -> None:
            raise asyncio.CancelledError

        monkeypatch.setattr(engine.browser, "_launch", launch)
        with pytest.raises(asyncio.CancelledError):
            await engine.scrape("https://example.com/page")


async def test_adapter_endpoint_failure_is_kept_when_the_page_read_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    launched = False

    async with Engine(gate=SchemeGate()) as engine:

        async def launch() -> None:
            nonlocal launched
            launched = True
            raise RuntimeError("Browser failure must not hide the adapter failure")

        monkeypatch.setattr(engine.browser, "_launch", launch)
        await engine.direct.close()
        engine.direct = DirectClient(
            engine.gate,
            transport=httpx.MockTransport(
                lambda _: httpx.Response(429, headers={"retry-after": "60"})
            ),
        )
        result = await engine.scrape("https://www.npmjs.com/package/example")
    assert launched
    assert result.status == "blocked" and result.tier == "adapter"
    assert result.http_status == 429
    assert result.block and "60" in result.block.evidence


async def test_connected_address_denial_has_private_address_kind(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with Engine(gate=SchemeGate()) as engine:

        async def launch() -> None:
            raise PermissionError("private_address: connected address 127.0.0.1")

        monkeypatch.setattr(engine.browser, "_launch", launch)
        result = await engine.scrape("https://example.com/page")
    assert result.status == "error"
    assert result.block and result.block.kind == "private_address"
    assert not result.markdown


async def test_cache_does_not_replace_repository_page_with_readme_view(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = "https://github.com/owner/project"
    payload = {
        "name": "README.md",
        "encoding": "base64",
        "content": base64.b64encode(
            ("A sufficiently long fixture readme with useful prose. " * 8).encode()
        ).decode(),
    }
    cache = SQLiteCache(tmp_path / "cache.db")
    async with Engine(cache=cache, gate=SchemeGate()) as engine:
        await engine.direct.close()
        engine.direct = DirectClient(
            engine.gate, transport=httpx.MockTransport(lambda _: httpx.Response(200, json=payload))
        )

        async def browser(
            requested: str, options: ScrapeOptions, deadline: float, *, use_passes: bool = False
        ) -> ScrapeResult:
            return ScrapeResult(
                Document(
                    url=requested,
                    final_url=requested,
                    status="ok",
                    markdown="Repository files and commits",
                    fetched_at=datetime.now(UTC),
                )
            )

        install_browser_read(monkeypatch, engine, browser)
        readme = await engine.scrape(url + "#readme")
        assert readme.status == "ok" and "fixture readme" in readme.markdown
        # The key of an ordinary read: browser recovery is on by default.
        stored = await cache.get(url + "#readme", ScrapeOptions(browser_recovery=True))
        assert stored is not None and stored.url.endswith("#readme")
        repository = await engine.scrape(url)
        assert repository.markdown == "Repository files and commits"
        assert not repository.cached
        assert (await engine.scrape(url + "#readme")).markdown == readme.markdown
