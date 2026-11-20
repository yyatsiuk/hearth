"""A failed required egress route cannot become an ordinary recoverable wall."""

import json
import logging
from contextlib import asynccontextmanager
from typing import ClassVar

import pytest

from hearth.config import Settings
from hearth.daemon.logging import JsonFormatter
from hearth.egress.errors import EgressUnavailable
from hearth.engine.browser_recovery import reader
from hearth.engine.router import Engine, ScrapeResult
from hearth.models import ScrapeOptions
from hearth.policy import PolicyGate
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


async def test_egress_failure_logs_stage_and_original_verdict_without_url(monkeypatch, caplog):
    async def ordinary(*args):
        return ScrapeResult(wall())

    async def fail(*args, **kwargs):
        raise EgressUnavailable("fixture")

    settings = Settings()
    url = "https://example-forum.com/secret-path?signature=private"
    with caplog.at_level(logging.WARNING):
        async with Engine(settings, gate=PolicyGate(settings, resolver=public_dns)) as engine:
            monkeypatch.setattr(engine, "_ladder", ordinary)
            monkeypatch.setattr(engine._recovery, "recover", fail)
            doc = await engine.scrape(url, ScrapeOptions(fresh=True, browser_recovery=True))
    assert doc.block and doc.block.kind == "egress_unavailable"
    records = [JsonFormatter().format(record) for record in caplog.records]
    events = [json.loads(record) for record in records]
    event = next(event for event in events if event.get("event") == "egress_unavailable")
    assert event["reader_phase"] == "browser_recovery" and event["route"] == "fixture"
    assert event["original_block"] == "cloudflare_challenge"
    assert 0 <= event["phase_ms"] <= event["milliseconds"]
    assert "secret-path" not in str(records) and "signature" not in str(records)
