"""Local TLS origin and CONNECT proxy coverage for dispatched recovery accounting."""

from pathlib import Path
from urllib.parse import urlsplit

import pytest

from hearth.config import PolicySettings, Settings
from hearth.egress.errors import EgressUnavailable
from hearth.fallback.firecrawl import FirecrawlClient
from hearth.policy.gate import PolicyGate
from tests.support.auth_proxy import AuthProxy, tls_fixture
from tests.support.egress_engine import REFERENCE, synthetic_credentials
from tests.support.fake_firecrawl import (
    KEY,
    Clock,
    Reply,
    blocked,
    fake_firecrawl,
    ledger,
    response,
    settings,
)
from tests.unit.test_firecrawl_credit_reconciliation import balance


@pytest.mark.parametrize("tunnel_refused", [True, pytest.param(False, marks=pytest.mark.slow)])
async def test_only_a_dispatched_origin_post_counts_through_a_connect_proxy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tunnel_refused: bool
) -> None:
    context, certificate = tls_fixture(tmp_path)
    monkeypatch.setattr("certifi.where", lambda: str(certificate))
    monkeypatch.setattr("hearth.egress.selection.load_proxy_credentials", synthetic_credentials)
    monkeypatch.setenv("HEARTH_TEST_FIRECRAWL_KEY", KEY)
    credits = ledger(tmp_path)
    clock = Clock()
    with fake_firecrawl(Reply(response(), delay_s=1.5), ssl_context=context) as api:
        api.usage_replies = (balance(100), balance(97))
        port = urlsplit(api.url).port
        assert port is not None
        async with AuthProxy("http", (port,)) as upstream:
            gate = PolicyGate(
                Settings(
                    policy_defaults=PolicySettings(
                        allow_private_hosts=True, default_jitter_s=0, default_min_interval_s=0
                    ),
                    egress={"fixed": {"proxy": upstream.url, "credentials": REFERENCE}},
                    routing={"scrape": "fixed"},
                ),
                clock=clock,
                sleep=clock.sleep,
            )
            async with FirecrawlClient(settings(api.url), credits, gate=gate) as client:
                if tunnel_refused:

                    async def refuse_scrape_tunnel() -> bool:
                        upstream.reject_auth = bool(api.usage_requests)
                        return True

                    with pytest.raises(EgressUnavailable):
                        await client.recover(blocked(), admit=refuse_scrape_tunnel)
                    assert len(api.usage_requests) == 1 and not api.requests
                    assert (
                        upstream.auth_attempts >= 2 and (await credits.usage()).measured_calls == 0
                    )
                    return
                document = await client.recover(blocked(), timeout_s=0.75)
            assert upstream.targets
        assert len(api.requests) == 1 and api.requests[0].path == "/v2/scrape"
    assert not document.ok and any("timeout" in w for w in document.diagnostics.warnings)
    usage = await credits.usage()
    assert (usage.measured_calls, usage.recovered, usage.unresolved_measured) == (1, 0, 1)
    assert (usage.used, usage.measured_credits, usage.uncertain) == (3, 0, 0)
