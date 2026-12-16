"""Unformatted diagnostic fields at input boundaries."""

import logging
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest

from hearth.config import HostPolicy, PolicySettings, SearchSettings, Settings
from hearth.crawl.run import _robots
from hearth.crawl.site_reader import SiteReader
from hearth.models import SearchOptions
from hearth.policy.gate import PolicyGate
from hearth.search.backend import SearxngBackend, failure_outcome, late_outcome

ROOT = "http://127.0.0.1/"


async def test_sitemap_pause_keeps_the_address_only_in_the_returned_cut(
    caplog: pytest.LogCaptureFixture,
) -> None:
    url = ROOT + "private/sitemap.xml?token=secret"
    gate = PolicyGate(Settings(policy_defaults=PolicySettings(allow_private_hosts=True)))
    gate.record_cooldown(url, "3600", http_status=503)
    io = SiteReader(gate=gate, transport=httpx.MockTransport(lambda r: pytest.fail("dispatched")))
    try:
        read = await io.read_sitemap(url, ROOT, seconds=1)
    finally:
        await io.close()
    assert read and read.cut and f"Address {ROOT}private/sitemap.xml asked to wait" in read.cut
    assert caplog.records[-1].msg == {
        "operation": "diagnostic",
        "event": "sitemap_unavailable",
        "host": "127.0.0.1",
        "reason": "paused",
    }


@pytest.mark.parametrize("status,kind", [(503, "http_503"), (0, "no_answer")])
async def test_sitemap_failure_kinds(
    caplog: pytest.LogCaptureFixture, status: int, kind: str
) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        if not status:
            raise httpx.ReadError("private failure")
        return httpx.Response(status)

    gate = PolicyGate(Settings(policy_defaults=PolicySettings(allow_private_hosts=True)))
    io = SiteReader(gate=gate, transport=httpx.MockTransport(answer))
    try:
        read = await io.read_sitemap(ROOT + "index.xml", ROOT, seconds=1)
    finally:
        await io.close()
    assert read and read.cut == ("HTTP 503" if status else "no answer (refused or failed)")
    assert caplog.records[-1].msg["reason"] == kind


def test_tuning_log_omits_the_unknown_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    (tmp_path / "config.toml").write_text(
        '[settle]\n"/private/owner/input" = 3\n', encoding="utf-8"
    )
    assert "/private/owner/input" in Settings().tuning_warnings()[0]
    assert caplog.records[-1].msg["detail"] == "Unknown tuning option"


async def test_backend_rows_keep_only_known_engine_names(caplog: pytest.LogCaptureFixture) -> None:
    backend = SearxngBackend(
        SearchSettings(disabled_engines=("yandex",)),
        transport=httpx.MockTransport(lambda r: httpx.Response(503)),
    )
    name = "private provider text /secret/item"
    with caplog.at_level(logging.INFO, logger="hearth.search"):
        try:
            await backend._ask_engine("guide", None, SearchOptions(), name, ("yandex",))
        finally:
            await backend.close()
        late_outcome(name, 1)
        failure_outcome("duckduckgo web", ValueError())
    rows = [r.msg for r in caplog.records if isinstance(r.msg, dict)]
    assert [(r["event"], r["engine"]) for r in rows] == [
        ("search_engine_request", "other"),
        ("search_backend_failed", "other"),
        ("search_engine_late", "other"),
        ("search_backend_failed", "duckduckgo web"),
    ]


async def test_unavailable_robots_logs_only_host(caplog: pytest.LogCaptureFixture) -> None:
    gate = PolicyGate(Settings(policy_defaults=PolicySettings(allow_private_hosts=True)))
    reader = SiteReader(
        gate=gate, transport=httpx.MockTransport(lambda request: httpx.Response(503))
    )
    try:
        await _robots(reader, ROOT + "private-folder?lookup")
    finally:
        await reader.close()
    assert caplog.records[-1].msg == {
        "operation": "diagnostic",
        "event": "robots_unavailable",
        "host": "127.0.0.1",
        "http_status": 503,
    }


async def test_refused_discovery_logs_only_host(caplog: pytest.LogCaptureFixture) -> None:
    root = "https://example-forum.com/"
    gate = PolicyGate(Settings(policy=(HostPolicy(host="example-forum.com", deny=True),)))
    reader = SiteReader(
        gate=gate, transport=httpx.MockTransport(lambda request: pytest.fail("dispatched"))
    )
    try:
        await reader.fetch(root + "private-folder?lookup", root)
    finally:
        await reader.close()
    assert caplog.records[-1].msg == {
        "operation": "diagnostic",
        "event": "discovery_refused",
        "host": "example-forum.com",
    }


async def test_sitemap_cut_reason_omits_network_error_text(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class BrokenStream(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield b"<urlset><url><loc>http://127.0.0.1/page</loc></url>"
            raise httpx.ReadError("private network detail")

    gate = PolicyGate(Settings(policy_defaults=PolicySettings(allow_private_hosts=True)))
    reader = SiteReader(
        gate=gate,
        transport=httpx.MockTransport(lambda request: httpx.Response(200, stream=BrokenStream())),
    )
    try:
        await reader.read_sitemap(ROOT + "private.xml?lookup", ROOT, seconds=1)
    finally:
        await reader.close()
    assert caplog.records[-1].msg == {
        "operation": "diagnostic",
        "event": "sitemap_cut",
        "host": "127.0.0.1",
        "reason": "a network error (ReadError)",
        "urls": 1,
    }
