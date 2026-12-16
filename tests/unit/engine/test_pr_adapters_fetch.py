"""Adapter request credentials stay out of reusable capture artifacts."""

import time
from pathlib import Path

import httpx
import pytest

from hearth.config import Settings
from hearth.engine.adapters.capture import AdapterCapture
from hearth.engine.adapters.fetch import FetchContext
from hearth.engine.direct.client import DirectClient, RawResource
from tests.support.engine_defaults import SchemeGate


async def no_browser(url: str) -> RawResource:
    raise AssertionError("No browser requests")


def context(direct: DirectClient, settings: Settings) -> FetchContext:
    return FetchContext(
        "https://example.com/", direct, SchemeGate(), no_browser, settings, time.monotonic() + 10
    )


async def test_stack_key_is_removed_from_capture_urls(tmp_path: Path) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.params["key"] == "synthetic-key"
        return httpx.Response(200, json={"items": []})

    async with DirectClient(SchemeGate(), transport=httpx.MockTransport(handle)) as direct:
        ctx = context(direct, Settings())
        resource = await ctx.fetch(
            "https://api.stackexchange.com/items?key=synthetic-key&site=test"
        )
    assert "synthetic-key" not in resource.url and "synthetic-key" not in resource.final_url
    capture = AdapterCapture("stackexchange", "https://stackoverflow.com/questions/1", (resource,))
    capture.save(tmp_path / "capture")
    assert all(
        "synthetic-key" not in file.read_text(encoding="utf-8")
        for file in (tmp_path / "capture").iterdir()
    )


async def test_github_uses_only_named_token_and_does_not_save_request_headers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FIXTURE_GITHUB_TOKEN", "synthetic-token")
    settings = Settings(adapters={"github": {"token_env": "FIXTURE_GITHUB_TOKEN"}})

    def handle(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer synthetic-token"
        return httpx.Response(200, json={})

    async with DirectClient(SchemeGate(), transport=httpx.MockTransport(handle)) as direct:
        ctx = context(direct, settings)
        resource = await ctx.github_api("https://api.github.com/repos/o/r")
    assert "synthetic-token" not in settings.model_dump_json()
    assert "authorization" not in resource.headers
