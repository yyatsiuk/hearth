import json
import logging
import socket
from datetime import UTC, datetime
from unittest.mock import patch

import httpx
import pytest
from anyio._backends._asyncio import AsyncIOBackend

from hearth.config import PolicySettings, Settings
from hearth.crawl.run import SiteReader
from hearth.daemon.logging import JsonFormatter
from hearth.egress.guarded import GuardedTransport
from hearth.policy.gate import PolicyGate


async def test_discovery_diagnostics_keep_safe_cause(caplog: pytest.LogCaptureFixture) -> None:
    def failed(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("SECRET_QUERY page content", request=request)

    gate = PolicyGate(Settings(policy_defaults=PolicySettings(allow_private_hosts=True)))
    reader = SiteReader(gate=gate, transport=httpx.MockTransport(failed))
    try:
        await reader.fetch("https://example.com/robots.txt?q=SECRET_QUERY", "https://example.com/")
        records = [json.loads(JsonFormatter().format(record)) for record in caplog.records]
        assert any(
            record.get("event") == "discovery_failed"
            and record.get("reason") == "ReadTimeout"
            and record.get("host") == "example.com"
            for record in records
        )
        assert "SECRET_QUERY" not in json.dumps(records)
    finally:
        await reader.close()


async def test_rebinding_never_attempts_a_private_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lookups = 0
    attempts: list[str] = []

    def dns(
        host: str | bytes, port: int | None, *args: object, **kwargs: object
    ) -> list[tuple[object, ...]]:
        nonlocal lookups
        if host in ("rebind.example", b"rebind.example"):
            lookups += 1
            address = "93.184.216.34" if lookups == 1 else "127.0.0.1"
        else:
            address = host.decode() if isinstance(host, bytes) else host
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (address, port or 0))]

    async def connect(cls: type, host: str, port: int, local_address: object = None) -> object:
        attempts.append(host)
        raise OSError("Test intercepted connection; no socket opened")

    monkeypatch.setattr(socket, "getaddrinfo", dns)
    monkeypatch.setattr(AsyncIOBackend, "connect_tcp", classmethod(connect))
    reader = SiteReader(gate=PolicyGate(Settings()))
    try:
        assert (
            await reader.fetch("http://rebind.example/robots.txt", "http://rebind.example/")
        ).status == 0
        assert attempts == []
    finally:
        await reader.close()


async def test_pinned_connections_keep_host_tls_identity_and_separate_pools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[int, httpx.Request]] = []

    async def public(host: str) -> tuple[str, ...]:
        return ("93.184.216.34",)

    async def handle(pool: httpx.AsyncHTTPTransport, request: httpx.Request) -> httpx.Response:
        seen.append((id(pool), request))
        return httpx.Response(200, content=b"ok")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle)
    transport = GuardedTransport(PolicyGate(Settings()), resolver=public)
    async with httpx.AsyncClient(transport=transport) as client:
        for host in ("one.example", "two.example"):
            assert (await client.get(f"https://{host}/docs")).text == "ok"
    assert len({pool for pool, _ in seen}) == 2
    for (_, request), host in zip(seen, ("one.example", "two.example"), strict=True):
        assert request.url.host == "93.184.216.34"
        assert request.headers["Host"] == host and request.extensions["sni_hostname"] == host


def test_plain_diagnostic_keeps_message_and_only_url_origins() -> None:
    record = logging.LogRecord(
        "hearth.test",
        logging.WARNING,
        __file__,
        1,
        "Read %s failed (%s)",
        ("https://user:secret@example.test:8443/private/page?q=secret#fragment", "ReadTimeout"),
        None,
    )
    assert json.loads(JsonFormatter().format(record))["message"] == (
        "Read https://example.test:8443/[redacted] failed (ReadTimeout)"
    )


def test_bad_format_uses_redacted_template() -> None:
    record = logging.LogRecord(
        "hearth.test",
        logging.WARNING,
        __file__,
        1,
        "%s %s https://example.test/private",
        ("a",),
        None,
    )
    assert (
        json.loads(JsonFormatter().format(record))["message"]
        == "%s %s https://example.test/[redacted]"
    )


def test_dict_formatter_bytes_match_main() -> None:
    record = logging.LogRecord(
        "hearth.test",
        logging.WARNING,
        __file__,
        1,
        {"operation": "diagnostic", "event": "sample", "count": 2},
        (),
        None,
    )
    with patch("hearth.daemon.logging.datetime") as clock:
        clock.now.return_value = datetime(2026, 1, 2, tzinfo=UTC)
        # Captured with the same record and clock on main.
        assert JsonFormatter().format(record) == (
            '{"time": "2026-01-02T00:00:00+00:00", "operation": "diagnostic", '
            '"event": "sample", "count": 2}'
        )


def test_vendor_lifespan_message_stays_metadata_only() -> None:
    record = logging.LogRecord(
        "uvicorn.error", logging.ERROR, __file__, 3, "private %s", ("data",), None
    )
    fields = json.loads(JsonFormatter().format(record))
    assert fields["logger"] == "uvicorn.error" and fields["status"] == "error"
    assert "message" not in fields


def test_traceback_keeps_classes_and_frames_without_exception_text(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def read() -> None:
        raise ValueError("PRIVATE_INPUT")

    try:
        try:
            read()
        except ValueError as error:
            raise RuntimeError("PRIVATE_WRAPPER") from error
    except RuntimeError:
        logging.getLogger("hearth.test").exception("Reader failed")

    fields = json.loads(JsonFormatter().format(caplog.records[-1]))
    trace = fields["traceback"]
    assert "RuntimeError" in trace and "ValueError" in trace
    assert f"{__name__}.read:" in trace
    assert "PRIVATE" not in trace and __file__ not in trace
