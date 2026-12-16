"""Real local HTTP coverage for fallback parsing, billing and safe request behavior."""

import asyncio
import gzip
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from itertools import pairwise
from pathlib import Path

import httpx
import pytest

from hearth.config import PolicySettings, Settings
from hearth.fallback.credits import CreditLedger
from hearth.fallback.firecrawl import FirecrawlClient
from hearth.models import Document
from hearth.output.render import render_document
from hearth.policy.gate import PolicyGate
from hearth.ports import DispatchLease
from tests.support.fake_firecrawl import (
    KEY,
    URL,
    Clock,
    Reply,
    api_gate,
    blocked,
    fake_firecrawl,
    ledger,
    mock_response,
    response,
    scrape_transport,
    settings,
)


@pytest.fixture(autouse=True)
def synthetic_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HEARTH_TEST_FIRECRAWL_KEY", KEY)


async def test_success_uses_exact_scrape_contract_and_records_actual_charge(tmp_path: Path) -> None:
    credits = ledger(tmp_path)
    with fake_firecrawl(Reply(response(credits=3))) as fake:
        async with FirecrawlClient(settings(fake.url), credits) as client:
            result = await client.recover(blocked())
        assert result.ok and result.tier == "fallback"
        assert result.markdown == "# Recovered\n\nUseful content."
        assert result.title == "Recovered article" and result.final_url == URL
        assert result.meta == {"provider": "firecrawl", "credits_used": "3"}
        assert result.block is None and result.error is None
        assert result.stats.chars == len(result.markdown) and result.stats.words > 0
        assert KEY not in result.model_dump_json()
        request = fake.requests[0]
        assert request.authorization == "Bearer " + KEY
        assert request.path == "/v2/scrape"
        assert json.loads(request.body) == {
            "url": URL,
            "formats": ["markdown"],
            "onlyMainContent": True,
            "storeInCache": False,
            "parsers": [{"type": "pdf", "mode": "fast", "maxPages": 1}, "image"],
        }
        usage = await credits.usage()
        assert usage.used == 3 and usage.reserved == 0 and usage.uncertain == 0
        assert (usage.measured_calls, usage.recovered, usage.measured_credits) == (1, 1, 3)


async def test_charged_failures_count_as_attempts_without_recoveries(tmp_path: Path) -> None:
    credits = ledger(tmp_path)
    wall = response(credits=2, markdown="Verify you are human to continue.")
    wall["data"]["metadata"]["title"] = "Security check"
    with fake_firecrawl(Reply(wall), Reply(response(credits=3, markdown="   "))) as fake:
        async with FirecrawlClient(settings(fake.url), credits) as client:
            for _ in range(2):
                result = await client.recover(blocked())
                assert not result.ok and not result.markdown
        assert len(fake.requests) == 2
    usage = await credits.usage()
    assert (usage.measured_calls, usage.recovered, usage.measured_credits) == (2, 0, 5)


PDF_URL = "https://example.com/reports/annual.pdf"


def blocked_pdf() -> Document:
    return blocked().model_copy(update={"url": PDF_URL, "final_url": PDF_URL})


async def spend(credits: CreditLedger, amount: int) -> None:
    reservation = await credits.reserve(200, credits=amount)
    assert reservation is not None
    await credits.finish(reservation, amount)


async def test_pdf_read_names_its_page_bound_and_reserves_it(tmp_path: Path) -> None:
    # A 29-page PDF was charged 29 credits against a 1-credit reservation (2026-12-08), so
    # the monthly cap did not hold. The request now bounds the pages it can be charged for.
    credits = ledger(tmp_path)
    reply = response(credits=20)
    reply["data"]["metadata"].update({"numPages": 20, "totalPages": 29})
    with fake_firecrawl(Reply(reply)) as fake:
        async with FirecrawlClient(settings(fake.url), credits) as client:
            result = await client.recover(blocked_pdf())
        body = json.loads(fake.requests[0].body)
    assert body["parsers"] == [{"type": "pdf", "mode": "fast", "maxPages": 20}, "image"]
    assert result.ok and result.tier == "fallback"
    assert any("20 of 29 PDF pages" in warning for warning in result.diagnostics.warnings)
    assert (await credits.usage()).used == 20


async def test_unexpected_page_counts_do_not_discard_a_paid_read(tmp_path: Path) -> None:
    credits = ledger(tmp_path)
    reply = response(credits=2)
    reply["data"]["metadata"].update({"numPages": "2", "totalPages": None})
    with fake_firecrawl(Reply(reply)) as fake:
        async with FirecrawlClient(settings(fake.url), credits) as client:
            result = await client.recover(blocked_pdf())
    assert result.ok and result.markdown
    assert any("text layer only, at most 20 pages" in w for w in result.diagnostics.warnings)


async def test_pdf_read_that_cannot_fit_its_page_bound_is_never_sent(tmp_path: Path) -> None:
    credits = ledger(tmp_path)
    await spend(credits, 185)
    with fake_firecrawl(Reply(response(credits=1))) as fake:
        async with FirecrawlClient(settings(fake.url), credits) as client:
            refused = await client.recover(blocked_pdf())
            assert refused.status == "blocked" and not fake.requests
            assert "20 credits" in render_document(refused)
            assert (await client.recover(blocked())).ok  # one page still fits
        assert len(fake.requests) == 1
    assert (await credits.usage()).used == 186


async def test_page_bound_is_a_tenth_of_a_small_cap(tmp_path: Path) -> None:
    credits = ledger(tmp_path)
    with fake_firecrawl(Reply(response(credits=3))) as fake:
        async with FirecrawlClient(settings(fake.url, cap=30), credits) as client:
            assert (await client.recover(blocked_pdf())).ok
        body = json.loads(fake.requests[0].body)
    assert body["parsers"][0]["maxPages"] == 3


@pytest.mark.parametrize(
    "status", ["ok", "error", "not_found", "login_wall", "consent_wall", "unsupported"]
)
async def test_non_blocked_document_never_spends(tmp_path: Path, status: str) -> None:
    credits = ledger(tmp_path)
    with fake_firecrawl() as fake:
        original = blocked().model_copy(update={"status": status})
        async with FirecrawlClient(settings(fake.url), credits) as client:
            assert await client.recover(original) == original
        assert not fake.requests and (await credits.usage()).calls == 0


async def test_cap_refusal_is_visible_and_does_not_dispatch(tmp_path: Path) -> None:
    credits = ledger(tmp_path)
    with fake_firecrawl(Reply(response())) as fake:
        async with FirecrawlClient(settings(fake.url, cap=1), credits) as client:
            assert (await client.recover(blocked())).ok
            refused = await client.recover(blocked())
        assert refused.status == "blocked" and len(fake.requests) == 1
        assert "credit" in render_document(refused).lower()
        assert refused.diagnostics.warnings


async def test_missing_credentials_never_reserves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("HEARTH_TEST_FIRECRAWL_KEY")
    credits = ledger(tmp_path)
    with fake_firecrawl() as fake:
        async with FirecrawlClient(settings(fake.url), credits) as client:
            result = await client.recover(blocked())
        assert result.status == "blocked" and "credential" in render_document(result).lower()
        assert not fake.requests and (await credits.usage()).calls == 0


@pytest.mark.parametrize("bad_credits", [None, -1, True, "1", 1.5, 2**100])
async def test_unknown_or_invalid_usage_retains_reservation(
    tmp_path: Path, bad_credits: object
) -> None:
    credits = ledger(tmp_path)
    with fake_firecrawl(Reply(response(credits=bad_credits))) as fake:
        async with FirecrawlClient(settings(fake.url, cap=1), credits) as client:
            result = await client.recover(blocked())
            later = await client.recover(blocked())
        assert result.status == later.status == "blocked"
        assert "usage" in render_document(result).lower()
        assert len(fake.requests) == 1
        usage = await credits.usage()
        assert usage.used == 0 and usage.reserved == 1 and usage.uncertain == 1


async def test_cancellation_retains_unknown_charge(tmp_path: Path) -> None:
    credits = ledger(tmp_path)
    with fake_firecrawl(Reply(response(), delay_s=0.1)) as fake:
        async with FirecrawlClient(settings(fake.url), credits) as client:
            task = asyncio.create_task(client.recover(blocked()))
            assert await asyncio.to_thread(fake.received.wait, 10)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        usage = await credits.usage()
        assert (usage.measured_calls, usage.recovered, usage.unresolved_measured) == (1, 0, 1)
        assert usage.uncertain == 1


async def test_policy_recheck_after_reservation_prevents_dispatch(tmp_path: Path) -> None:
    credits = ledger(tmp_path)
    checks = []

    async def deny() -> bool:
        checks.append(await credits.usage())
        return False

    with fake_firecrawl() as fake:
        async with FirecrawlClient(settings(fake.url), credits) as client:
            result = await client.recover(blocked(), admit=deny)
        assert len(checks) == 2 and all(check.reserved == 1 for check in checks)
        assert not fake.usage_requests
        assert not fake.requests
        assert result.status == "blocked" and "policy" in render_document(result).lower()
        usage = await credits.usage()
        assert usage.used == usage.reserved == usage.uncertain == 0
        assert usage.measured_calls == 0


async def test_independent_client_gates_cannot_burst_queued_reservations(tmp_path: Path) -> None:
    clock = Clock()
    barrier = asyncio.Barrier(9)
    starts: list[float] = []

    def receive(request: httpx.Request) -> httpx.Response:
        starts.append(clock())
        return mock_response()

    async def recover() -> bool:
        queued = False

        async def admit() -> bool:
            nonlocal queued
            if not queued:
                queued = True
                await barrier.wait()
            return True

        credits = CreditLedger(tmp_path / "shared.db", clock=clock, sleep=clock.sleep)
        async with (
            httpx.AsyncClient(transport=scrape_transport(receive)) as http,
            FirecrawlClient(
                settings("http://127.0.0.1/v2/scrape"), credits, gate=api_gate(), http_client=http
            ) as client,
        ):
            return (await client.recover(blocked(), admit=admit)).ok

    async with asyncio.timeout(30):
        assert all(await asyncio.gather(*(recover() for _ in range(9))))
    assert len(starts) == 9
    assert all(later - earlier >= 7.5 for earlier, later in pairwise(starts))


async def test_cancel_during_dispatch_handoff_releases_unsent_reservation(tmp_path: Path) -> None:
    clock = Clock()
    credits = CreditLedger(tmp_path / "cancel.db", clock=clock, sleep=clock.sleep)
    preceding = await credits.reserve(5)
    assert preceding is not None
    checking = asyncio.Event()
    requests: list[httpx.Request] = []

    async def admit() -> bool:
        checking.set()
        return True

    def receive(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return mock_response()

    async with (
        httpx.AsyncClient(transport=scrape_transport(receive)) as http,
        FirecrawlClient(
            settings("http://127.0.0.1/v2/scrape"), credits, http_client=http
        ) as client,
        credits.dispatch(preceding),
    ):
        task = asyncio.create_task(client.recover(blocked(), admit=admit))
        await asyncio.wait_for(checking.wait(), 10)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    await credits.finish(preceding, 0)
    assert not requests
    usage = await credits.usage()
    assert usage.used == usage.reserved == usage.uncertain == 0


async def test_cancel_during_connection_before_headers_is_known_zero(tmp_path: Path) -> None:
    credits = ledger(tmp_path)
    connecting = asyncio.Event()

    async def receive(request: httpx.Request) -> httpx.Response:
        await request.extensions["trace"]("connection.connect_tcp.started", {})
        connecting.set()
        await asyncio.Event().wait()
        raise AssertionError("Cancelled connection cannot send headers")

    async with (
        httpx.AsyncClient(transport=scrape_transport(receive)) as http,
        FirecrawlClient(
            settings("http://127.0.0.1/v2/scrape"), credits, http_client=http
        ) as client,
    ):
        task = asyncio.create_task(client.recover(blocked()))
        await asyncio.wait_for(connecting.wait(), 10)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    usage = await credits.usage()
    assert usage.used == usage.reserved == usage.uncertain == 0


async def test_secret_echo_in_success_content_is_not_returned(tmp_path: Path) -> None:
    credits = ledger(tmp_path)
    with fake_firecrawl(Reply(response(markdown=f"Your authorization: {KEY}"))) as fake:
        async with FirecrawlClient(settings(fake.url), credits) as client:
            result = await client.recover(blocked())
        assert result.status == "blocked" and KEY not in result.model_dump_json()
        assert (await credits.usage()).used == 1


async def test_oversized_payload_is_refused_with_unknown_usage(tmp_path: Path) -> None:
    credits = ledger(tmp_path)
    with fake_firecrawl(Reply(b"x" * (5 * 1024 * 1024 + 1))) as fake:
        async with FirecrawlClient(settings(fake.url), credits) as client:
            result = await client.recover(blocked())
        assert result.status == "blocked" and (await credits.usage()).uncertain == 1


async def test_cancel_before_dispatch_releases_known_zero_reservation(tmp_path: Path) -> None:
    credits = ledger(tmp_path)
    checking = asyncio.Event()

    async def slow_policy() -> bool:
        checking.set()
        await asyncio.Event().wait()
        return True

    with fake_firecrawl() as fake:
        async with FirecrawlClient(settings(fake.url), credits) as client:
            task = asyncio.create_task(client.recover(blocked(), admit=slow_policy))
            await asyncio.wait_for(checking.wait(), 10)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert not fake.requests
        usage = await credits.usage()
        assert usage.used == usage.reserved == usage.uncertain == 0


@pytest.mark.parametrize("balance_available", [False, pytest.param(True, marks=pytest.mark.slow)])
async def test_response_loss_counts_one_failed_attempt_across_reconciliation(
    tmp_path: Path, balance_available: bool
) -> None:
    credits = ledger(tmp_path)
    lost_response = (
        Reply(response(), delay_s=1.25) if balance_available else Reply(b"", disconnect=True)
    )
    with fake_firecrawl(lost_response, Reply(response())) as fake:
        if balance_available:
            fake.usage_replies = tuple(
                Reply(
                    {
                        "success": True,
                        "data": {
                            "remainingCredits": remaining,
                            "billingPeriodStart": "2026-11-01",
                            "billingPeriodEnd": "2026-12-01",
                        },
                    }
                )
                for remaining in (100, 97)
            )
        async with FirecrawlClient(settings(fake.url), credits) as client:
            result = await client.recover(blocked(), timeout_s=0.75 if balance_available else 30)
        assert result.status == "blocked" and len(fake.requests) == 1
        if balance_available:
            assert any("timeout" in warning for warning in result.diagnostics.warnings)
    usage = await credits.usage()
    assert (
        usage.measured_calls,
        usage.recovered,
        usage.measured_credits,
        usage.unresolved_measured,
    ) == (1, 0, 0, 1)
    assert (usage.used, usage.uncertain) == ((3, 0) if balance_available else (0, 1))


@pytest.mark.parametrize("started_headers", [False, True])
async def test_unconfirmed_header_write_preserves_billing_without_claiming_dispatch(
    tmp_path: Path, started_headers: bool
) -> None:
    async def disconnect(request: httpx.Request) -> httpx.Response:
        if started_headers:
            await request.extensions["trace"]("http11.send_request_headers.started", {})
        raise httpx.WriteError("Connection unavailable", request=request)

    credits = ledger(tmp_path)
    async with (
        httpx.AsyncClient(transport=scrape_transport(disconnect)) as http,
        FirecrawlClient(
            settings("http://127.0.0.1/v2/scrape"), credits, http_client=http
        ) as client,
    ):
        result = await client.recover(blocked())
    assert not result.ok
    usage = await credits.usage()
    assert (usage.uncertain, usage.measured_calls) == (1, 0)


async def test_encoded_payload_is_refused_before_expansion(tmp_path: Path) -> None:
    compressed = gzip.compress(json.dumps(response()).encode())
    credits = ledger(tmp_path)
    with fake_firecrawl(Reply(compressed, headers=(("Content-Encoding", "gzip"),))) as fake:
        async with FirecrawlClient(settings(fake.url), credits) as client:
            result = await client.recover(blocked())
        assert result.status == "blocked" and (await credits.usage()).uncertain == 1


async def test_denied_api_endpoint_never_receives_key_or_request(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    credits = ledger(tmp_path)
    with fake_firecrawl(Reply(response())) as fake:
        async with FirecrawlClient(
            settings(fake.url), credits, gate=api_gate(denied=True)
        ) as client:
            result = await client.recover(blocked())
        assert result.status == "blocked" and "policy" in render_document(result).lower()
        assert KEY not in result.model_dump_json() + caplog.text
        assert not fake.requests
        usage = await credits.usage()
        assert usage.used == usage.reserved == usage.uncertain == 0


async def test_api_host_concurrency_is_enforced_at_real_socket(tmp_path: Path) -> None:
    credits = ledger(tmp_path)
    gate = api_gate()
    with fake_firecrawl(*(Reply(response(), delay_s=0.03) for _ in range(3))) as fake:
        async with FirecrawlClient(settings(fake.url), credits, gate=gate) as client:
            results = await asyncio.gather(*(client.recover(blocked()) for _ in range(3)))
        assert all(result.ok for result in results)
        assert len(fake.requests) == 3 and fake.peak_active == 1
        assert gate._last_start["127.0.0.1"] >= 15


def _no_provider_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    """The 7.5 s provider floor is asserted with a fake clock elsewhere. A peer check
    does not depend on it."""
    monkeypatch.setattr(PolicyGate, "set_service_floor", lambda self, url, delay: None)
    monkeypatch.setattr("hearth.fallback.credits._START_INTERVAL_S", 0.0)
    monkeypatch.setattr("hearth.fallback.dispatch_gate._INTERVAL_S", 0.0)


@pytest.mark.slow
async def test_connected_api_peer_is_checked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_provider_wait(monkeypatch)
    seen: list[str] = []

    class RejectPeer(PolicyGate):
        def address_allowed(self, ip: str) -> bool:
            seen.append(ip)
            return False

    gate = RejectPeer(Settings(policy_defaults=PolicySettings(allow_private_hosts=True)))
    credits = ledger(tmp_path)
    with fake_firecrawl(Reply(response())) as fake:
        async with FirecrawlClient(settings(fake.url), credits, gate=gate) as client:
            result = await client.recover(blocked())
        assert result.status == "blocked" and "peer" in render_document(result).lower()
        assert seen == ["127.0.0.1", "127.0.0.1"] and len(fake.requests) == 1
        assert len(fake.usage_requests) == 1
        assert (await credits.usage()).uncertain == 1


async def test_api_queue_cancellation_is_known_zero_before_target_recheck(tmp_path: Path) -> None:
    waiting = asyncio.Event()
    checked = asyncio.Event()

    class WaitingGate(PolicyGate):
        @asynccontextmanager
        async def network_slot(self, url: str) -> AsyncIterator[DispatchLease]:
            waiting.set()
            async with super().network_slot(url) as lease:
                yield lease

    gate = WaitingGate(api_gate().settings)
    credits = ledger(tmp_path)

    async def admit() -> bool:
        checked.set()
        return True

    with fake_firecrawl() as fake:
        async with (
            FirecrawlClient(settings(fake.url), credits, gate=gate) as client,
            gate.slot(fake.url),
        ):
            task = asyncio.create_task(client.recover(blocked(), admit=admit))
            try:
                await asyncio.wait_for(waiting.wait(), 10)
                assert not checked.is_set()
            finally:
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
        assert not fake.requests
        usage = await credits.usage()
        assert usage.used == usage.reserved == usage.uncertain == 0


async def test_api_redirect_is_not_followed(tmp_path: Path) -> None:
    credits = ledger(tmp_path)
    with (
        fake_firecrawl(Reply(response())) as destination,
        fake_firecrawl(Reply(b"", 307, headers=(("Location", destination.url),))) as fake,
    ):
        async with FirecrawlClient(settings(fake.url), credits) as client:
            result = await client.recover(blocked())
        assert result.status == "blocked" and len(fake.requests) == 1
        assert not destination.requests
        assert (await credits.usage()).uncertain == 1
