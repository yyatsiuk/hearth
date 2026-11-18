"""A failed required egress route cannot become an ordinary recoverable wall."""

from contextlib import asynccontextmanager
from typing import ClassVar

import pytest

from hearth.config import Settings
from hearth.egress.errors import EgressUnavailable
from hearth.engine.browser_recovery import reader
from hearth.models import ScrapeOptions
from hearth.policy import PolicyGate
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
