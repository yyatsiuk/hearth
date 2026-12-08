"""Provider failures must preserve availability, credit caps and Retry-After."""

import json
from pathlib import Path

import pytest

from hearth.fallback.credits import CreditLedger
from hearth.fallback.firecrawl import FirecrawlClient
from tests.support.fake_firecrawl import (
    KEY,
    Clock,
    RecordedRequest,
    Reply,
    blocked,
    fake_firecrawl,
    response,
    settings,
)


async def test_default_provider_engines_recover_a_blocked_page(tmp_path: Path) -> None:
    clock = Clock()
    ledger = CreditLedger(tmp_path / "engines.db", clock=clock, sleep=clock.sleep)
    with fake_firecrawl(Reply(response())) as fake:
        original = fake.reply

        def receive(request: RecordedRequest) -> Reply:
            reply = original(request)
            payload = json.loads(request.body)
            # A live run failed with proxy="basic", parsers=[] and blockAds=false (2026-11-15).
            # The PDF page bound keeps Firecrawl's default parser and engine selection.
            if {"proxy", "blockAds"} & set(payload) or payload.get("parsers") == []:
                return Reply({"success": False, "error": "Synthetic engine selection failure"}, 500)
            return reply

        fake.reply = receive
        async with FirecrawlClient(settings(fake.url), ledger) as client:
            result = await client.recover(blocked())
        assert result.ok and result.tier == "fallback"
        assert result.stats.words > 0 and (await ledger.usage()).used == 1


def balance(remaining: int, *, period: str = "2026-11-01T00:00:00Z") -> Reply:
    return Reply(
        {
            "success": True,
            "data": {
                "remainingCredits": remaining,
                "planCredits": 500,
                "billingPeriodStart": period,
                "billingPeriodEnd": "2026-12-01T00:00:00Z",
            },
        }
    )


async def test_lost_response_reconciles_credit_usage_delta(tmp_path: Path) -> None:
    clock = Clock()
    ledger = CreditLedger(tmp_path / "credits.db", clock=clock, sleep=clock.sleep)
    with fake_firecrawl(Reply(b"", disconnect=True), Reply(response())) as fake:
        fake.usage_replies = (balance(100), balance(97))
        async with FirecrawlClient(settings(fake.url, cap=4), ledger) as client:
            result = await client.recover(blocked())
            assert result.status == "blocked"
            usage = await ledger.usage()
            assert (usage.used, usage.reserved, usage.uncertain) == (3, 0, 0)
            assert "reconciled" in " ".join(result.diagnostics.warnings)
            assert len(fake.usage_requests) == 2
            assert all(r.path == "/v2/team/credit-usage" for r in fake.usage_requests)
            assert all(r.authorization == "Bearer " + KEY for r in fake.usage_requests)
            assert KEY not in result.model_dump_json()
            assert (await client.recover(blocked())).ok
            assert (await client.recover(blocked())).status == "blocked"
        assert len(fake.requests) == 2


@pytest.mark.parametrize(
    "after", [balance(100), balance(110), balance(97, period="2026-12-01T00:00:00Z")]
)
async def test_unattributable_balance_retains_estimate_without_locking_month(
    tmp_path: Path,
    after: Reply,
) -> None:
    clock = Clock()
    ledger = CreditLedger(tmp_path / "credits.db", clock=clock, sleep=clock.sleep)
    with fake_firecrawl(Reply(b"", disconnect=True), Reply(response())) as fake:
        fake.usage_replies = (balance(100), after)
        async with FirecrawlClient(settings(fake.url, cap=2), ledger) as client:
            assert (await client.recover(blocked())).status == "blocked"
            assert len(fake.usage_requests) == 2
            usage = await ledger.usage()
            assert (usage.used, usage.reserved, usage.uncertain) == (0, 1, 1)
            assert (await client.recover(blocked())).ok
            assert (await client.recover(blocked())).status == "blocked"


@pytest.fixture(autouse=True)
def synthetic_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HEARTH_TEST_FIRECRAWL_KEY", KEY)


async def test_lost_response_counts_estimate_and_allows_remaining_cap(tmp_path: Path) -> None:
    clock = Clock()
    ledger = CreditLedger(tmp_path / "credits.db", clock=clock, sleep=clock.sleep)
    with fake_firecrawl(Reply(b"", disconnect=True), Reply(response())) as fake:
        async with FirecrawlClient(settings(fake.url, cap=2), ledger) as client:
            assert (await client.recover(blocked())).status == "blocked"
            assert (await client.recover(blocked())).ok
            assert (await client.recover(blocked())).status == "blocked"
        usage = await ledger.usage()
        assert (usage.used, usage.reserved, usage.uncertain) == (1, 1, 1)
        assert len(fake.requests) == 2
