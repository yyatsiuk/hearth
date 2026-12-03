"""Authenticated GitHub reads through the adapter and changes share one daemon credential."""

import asyncio
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import date
from unittest.mock import AsyncMock

import httpx
import pytest
from pydantic import SecretStr

from hearth.changes.models import Target
from hearth.config import Settings
from hearth.config.github_auth import github_credentials
from hearth.engine import Engine
from hearth.engine.direct.client import DirectClient
from hearth.fallback import credentials
from hearth.models import ScrapeOptions
from tests.support.engine_defaults import NullCache, SchemeGate

ISSUE = "https://github.com/demo/repo/issues/1"
REPO = Target(ecosystem="github", name="demo/repo")
TODAY = date(2026, 1, 1)
INVENTED = "obviously-invented-for-tests"
CHANGED = "another-invented-test-value"


@asynccontextmanager
async def github_engine(
    config: dict[str, str], handler: Callable[[httpx.Request], httpx.Response]
) -> AsyncIterator[Engine]:
    settings = Settings(adapters={"github": config})
    async with Engine(settings, cache=NullCache(), gate=SchemeGate()) as engine:
        await engine.direct.close()
        engine.direct = DirectClient(engine.gate, transport=httpx.MockTransport(handler))
        yield engine


@pytest.mark.parametrize("reference", ["keychain:invented-item", "gh-cli"])
async def test_shared_token_resolved_once_and_refreshed_after_api_401(
    reference: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    resolve = AsyncMock(side_effect=[SecretStr(INVENTED), SecretStr(CHANGED)])
    monkeypatch.setattr(credentials, "load_api_key", resolve)
    sent: list[str | None] = []

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(request.headers.get("authorization"))
        if len(sent) == 2:
            return httpx.Response(401)
        return httpx.Response(200, json={"title": "Issue"} if len(sent) == 3 else [])

    monkeypatch.delenv("INVENTED_ABSENT_ENV", raising=False)
    config = {"credentials": reference, "token_env": "INVENTED_ABSENT_ENV"}
    async with github_engine(config, handle) as engine:
        resolve.assert_not_awaited()
        await engine.changes(REPO, TODAY)
        result = await engine._adapter(ISSUE, ScrapeOptions(), time.monotonic() + 10)
    assert result and result.result.document.ok
    assert sent == [f"Bearer {INVENTED}"] * 2 + [f"Bearer {CHANGED}"] * 2
    assert [call.args for call in resolve.await_args_list] == [(reference,), (reference,)]


async def test_a_second_401_finishes_and_does_not_expose_the_value(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    resolve = AsyncMock(return_value=SecretStr(INVENTED))
    monkeypatch.setattr(credentials, "load_api_key", resolve)
    async with github_engine(
        {"credentials": "keychain:invented-rejected"}, lambda _: httpx.Response(401)
    ) as engine:
        report = await engine.changes(REPO, TODAY)
    assert report.error and "401" in report.error
    assert resolve.await_count == 2
    assert INVENTED not in report.model_dump_json() + caplog.text


async def test_one_lookup_for_concurrent_first_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    async def lookup(reference: str) -> SecretStr:
        await asyncio.sleep(0)
        return SecretStr(INVENTED)

    resolve = AsyncMock(side_effect=lookup)
    monkeypatch.setattr(credentials, "load_api_key", resolve)

    def handle(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == f"Bearer {INVENTED}"
        return httpx.Response(200, json=[])

    async with github_engine({"credentials": "keychain:invented-concurrent"}, handle) as engine:
        await asyncio.gather(engine.changes(REPO, TODAY), engine.changes(REPO, TODAY))
    resolve.assert_awaited_once()


async def test_environment_wins_and_redirect_and_raw_blob_are_anonymous(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("INVENTED_GITHUB_ENV", INVENTED)
    sent: list[tuple[str, str | None]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append((request.url.host, request.headers.get("authorization")))
        if request.url.host == "api.github.com":
            return httpx.Response(302, headers={"Location": "https://redirect.example/releases"})
        return (
            httpx.Response(200, json=[])
            if request.url.host == "redirect.example"
            else httpx.Response(200, text="file")
        )

    async def no_reference(reference: str) -> SecretStr:
        raise AssertionError("Unexpected reference lookup")

    monkeypatch.setattr(credentials, "load_api_key", no_reference)
    async with github_engine(
        {"credentials": "gh-cli", "token_env": "INVENTED_GITHUB_ENV"}, handle
    ) as engine:
        await engine.changes(REPO, TODAY)
        blob = await engine._adapter(
            "https://github.com/demo/repo/blob/main/demo.txt",
            ScrapeOptions(),
            time.monotonic() + 10,
        )
    assert blob and blob.result.document.ok
    assert sent == [
        ("api.github.com", f"Bearer {INVENTED}"),
        ("redirect.example", None),
        ("raw.githubusercontent.com", None),
    ]


@pytest.mark.parametrize(
    "link",
    ["https://other.example/page", "http://api.github.com/page", "https://api.github.com:444/page"],
)
async def test_neither_paginator_follows_links_off_the_https_api_origin(
    link: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("INVENTED_PAGING_ENV", INVENTED)
    seen: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        assert request.headers["authorization"] == f"Bearer {INVENTED}"
        body = (
            [{"tag_name": "v1", "published_at": "2026-02-01T00:00:00Z"}]
            if "releases" in request.url.path
            else ([] if "comments" in request.url.path else {"title": "Issue"})
        )
        return httpx.Response(200, json=body, headers={"Link": f'<{link}>; rel="next"'})

    async with github_engine({"token_env": "INVENTED_PAGING_ENV"}, handle) as engine:
        report = await engine.changes(REPO, TODAY)
        adapter = await engine._adapter(ISSUE, ScrapeOptions(), time.monotonic() + 10)
    assert report.error and "pagination" in report.error
    assert adapter and "pagination" in (adapter.result.document.error or "")
    assert len(seen) == 3 and link not in seen


async def test_missing_reference_explains_anonymous_quota_on_both_paths(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resolve = AsyncMock(return_value=None)
    monkeypatch.setattr(credentials, "load_api_key", resolve)

    def handle(request: httpx.Request) -> httpx.Response:
        assert "authorization" not in request.headers
        return httpx.Response(403, headers={"x-ratelimit-remaining": "0"})

    async with github_engine({"credentials": "keychain:invented-missing"}, handle) as engine:
        report = await engine.changes(REPO, TODAY)
        adapter = await engine._adapter(ISSUE, ScrapeOptions(), time.monotonic() + 10)
    assert adapter and adapter.result.document.block and report.error
    for message in (report.error, adapter.result.document.block.suggestion):
        assert "[adapters.github] credentials" in message and "could not be resolved" in message
        assert "invented-missing" not in message


async def test_doctor_can_recheck_a_repaired_reference_without_restarting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resolve = AsyncMock(side_effect=[None, SecretStr(INVENTED)])
    monkeypatch.setattr(credentials, "load_api_key", resolve)
    settings = Settings(adapters={"github": {"credentials": "keychain:invented-repaired"}})
    auth = github_credentials(settings.adapters.github)
    assert (await auth.get()).value is None
    status = await auth.status()
    assert status.uses_token and status.source == "macOS Keychain"
    assert INVENTED not in status.model_dump_json() + status.detail
    assert (await auth.get()).value == SecretStr(INVENTED)
    assert resolve.await_count == 2


def test_configured_reference_is_outside_daemon_policy_fingerprint() -> None:
    baseline = Settings().policy_hash
    for ref in ("gh-cli", "keychain:invented-item"):
        assert Settings(adapters={"github": {"credentials": ref}}).policy_hash == baseline
