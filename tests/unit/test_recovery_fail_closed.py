"""Required routes fail closed while optional recovery preserves an observed wall."""

import json
import logging
from contextlib import asynccontextmanager
from typing import ClassVar

import pytest

from hearth.config import Settings
from hearth.daemon.logging import JsonFormatter
from hearth.egress.errors import EgressUnavailable
from hearth.engine.challenge import reader
from hearth.engine.result import ScrapeResult
from hearth.engine.router import Engine
from hearth.models import ScrapeOptions
from hearth.policy.gate import PolicyGate
from tests.unit.test_browser_recovery_integration import wall
from tests.unit.test_fallback_policy import public_dns


@pytest.mark.parametrize("during_enter", [False, True])
async def test_required_route_failure_propagates(monkeypatch, during_enter):
    failure = EgressUnavailable("required-route")

    class Bridge:
        proxy: ClassVar[dict[str, str]] = {"server": "http://127.0.0.1:12345"}

        def __init__(self, gate):
            self.failure = failure

        async def __aenter__(self):
            if during_enter:
                raise failure
            return self

        async def __aexit__(self, *args):
            pass

    @asynccontextmanager
    async def browser(proxy, **kwargs):
        assert proxy == Bridge.proxy
        raise RuntimeError("Navigation failed after relay lost its required route")
        yield  # pragma: no cover

    monkeypatch.setattr(reader, "ProxyBridge", Bridge)
    monkeypatch.setattr(reader, "open_recovery_browser", browser)
    settings = Settings()
    with pytest.raises(EgressUnavailable, match="required-route"):
        await reader.read_with_artifact(
            "https://example-forum.com/article",
            settings=settings,
            gate=PolicyGate(settings, resolver=public_dns),
            options=ScrapeOptions(),
        )


@pytest.mark.parametrize("error_type", [EgressUnavailable, RuntimeError])
async def test_optional_recovery_error_keeps_the_wall_and_logs_without_url(
    monkeypatch, caplog, error_type
):
    async def ordinary(*args):
        return ScrapeResult(
            wall().model_copy(update={"url": url, "final_url": url, "http_status": 403})
        )

    async def fail(*args, **kwargs):
        raise error_type("fixture")

    async def should_not_continue(*args, **kwargs):
        pytest.fail("An exceptional recovery failure should keep the public verdict")

    settings = Settings()
    url = "https://example-forum.com/secret-path?signature=private"
    with caplog.at_level(logging.WARNING):
        async with Engine(settings, gate=PolicyGate(settings, resolver=public_dns)) as engine:
            monkeypatch.setattr(engine.public, "read", ordinary)
            monkeypatch.setattr(engine._recovery, "recover", fail)
            monkeypatch.setattr(engine.page_recovery.copies, "read", should_not_continue)
            monkeypatch.setattr(engine._fallback, "recover", should_not_continue)
            doc = await engine.scrape(url, ScrapeOptions(fresh=True, browser_recovery=True))
    assert doc.status == "blocked" and doc.http_status == 403
    assert doc.block and doc.block.kind == "cloudflare_challenge"
    assert doc.diagnostics.warnings == ("browser_recovery_failed",)
    assert doc.meta["recovery_inspection_error_class"] == error_type.__name__
    event_input = next(
        r.msg for r in caplog.records if isinstance(r.msg, dict) and r.msg.get("retained_original")
    )
    assert event_input["host"] == "example-forum.com"
    records = [JsonFormatter().format(record) for record in caplog.records]
    events = [json.loads(record) for record in records]
    event = next(event for event in events if event.get("retained_original"))
    assert event["reader_phase"] == "browser_recovery"
    if error_type is EgressUnavailable:
        assert event["event"] == "egress_unavailable" and event["route"] == "fixture"
    assert event["original_block"] == "cloudflare_challenge"
    assert "secret-path" not in str(records) and "signature" not in str(records)


async def test_primary_route_failure_logs_only_host(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def fail(*args: object) -> ScrapeResult:
        raise EgressUnavailable("fixture")

    settings = Settings()
    async with Engine(settings, gate=PolicyGate(settings, resolver=public_dns)) as engine:
        monkeypatch.setattr(engine.public, "read", fail)
        await engine.scrape("https://example-forum.com/private-path?token=lookup")
    event = next(
        r.msg
        for r in caplog.records
        if isinstance(r.msg, dict) and r.msg.get("event") == "egress_unavailable"
    )
    assert event["host"] == "example-forum.com"
