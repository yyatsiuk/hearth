"""Adaptive pacing must speed up only on stable success and share every backoff."""

import asyncio
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import pytest

from hearth.cache.store import SQLiteCache
from hearth.config import HostPolicy, PolicySettings, Settings
from hearth.daemon.batch import batch_scrape
from hearth.engine import Engine
from hearth.engine.adapters.cooldown import EndpointCooldown
from hearth.engine.direct import api_data
from hearth.engine.direct.client import DirectClient
from hearth.engine.result import ScrapeResult
from hearth.models import Document, ScrapeOptions
from hearth.policy.gate import PolicyGate
from hearth.policy.throttle import AdaptiveThrottle, retry_after_seconds
from hearth.request_context import request_scope
from hearth.tools.requests import BatchRequest
from tests.support.platform import SLOW_MACHINE


def test_stable_windows_ramp_and_latency_spike_backs_off() -> None:

    throttle = AdaptiveThrottle(max_concurrency=4, min_interval_s=0.25)
    for _ in range(10):
        throttle.observe("example-forum.com", latency_s=1, status="ok")
    assert throttle.limits("example-forum.com") == (3, 0.25)
    for _ in range(10):
        throttle.observe("example-forum.com", latency_s=1.5, status="ok")
    assert throttle.limits("example-forum.com") == (4, 0.25)
    # Back off when the median latency rises across successive windows.
    for _ in range(10):
        throttle.observe("example-forum.com", latency_s=2.26, status="ok")
    assert throttle.limits("example-forum.com") == (2, 0.5)


def test_stable_latency_distribution_does_not_exponentially_back_off() -> None:
    throttle = AdaptiveThrottle(max_concurrency=4, min_interval_s=0.25)
    for index in range(200):
        throttle.observe("example-forum.com", status="ok", latency_s=(50 + index * 37 % 151) / 1000)
    assert throttle.limits("example-forum.com") == (4, 0.25)


@pytest.mark.parametrize(
    "status,http_status", [("blocked", 403), ("error", 429), ("ok", 503), ("timeout", None)]
)
def test_failures_back_off(status: str, http_status: int | None) -> None:

    throttle = AdaptiveThrottle(max_concurrency=4, min_interval_s=0.25)
    throttle.observe(
        "example-forum.com",
        latency_s=1,
        status=status,
        http_status=http_status,
    )
    assert throttle.limits("example-forum.com") == (1, 1.0)
    assert throttle.limits("another.example") == (2, 0.5)


def test_repeated_failures_stop_at_the_interval_ceiling() -> None:
    throttle = AdaptiveThrottle(max_concurrency=4, min_interval_s=0.25)
    for _ in range(10):
        throttle.observe("example-forum.com", latency_s=30, status="timeout")
    # Unbounded doubling left 512 s between starts after ten timeouts (2026-11-25).
    assert throttle.limits("example-forum.com") == (1, 8.0)


def test_successes_halve_a_backed_off_interval_to_the_floor() -> None:
    throttle = AdaptiveThrottle(max_concurrency=4, min_interval_s=0.25)
    for _ in range(10):
        throttle.observe("example-forum.com", latency_s=30, status="timeout")
    windows = []
    for _ in range(5):
        for _ in range(10):
            throttle.observe("example-forum.com", latency_s=0.2, status="ok")
        windows.append(throttle.limits("example-forum.com"))
    # Fifty successes take the ceiling back to the floor; subtracting 0.125 s per window
    # needed 620 from 8 s and about 41,000 from 512 s.
    assert windows == [(2, 4.0), (3, 2.0), (4, 1.0), (4, 0.5), (4, 0.25)]


def slowed_gate() -> tuple[PolicyGate, list[float]]:
    clock = [0.0]

    async def sleep(seconds: float) -> None:
        clock[0] += seconds

    settings = Settings(policy_defaults=PolicySettings(allow_private_hosts=True))
    return PolicyGate(settings, clock=lambda: clock[0], sleep=sleep, random=lambda: 0), clock


async def test_slowed_host_returns_to_defaults_after_quiet_period() -> None:
    gate, clock = slowed_gate()
    with request_scope("batch"):
        for _ in range(10):
            gate.record_response("http://127.0.0.1/a", status="timeout", latency_s=30)
        clock[0] = 599.0
        assert gate._limits("127.0.0.1") == (1, 8.0)
        clock[0] = 600.0
        assert gate._limits("127.0.0.1") == (2, 0.5)


async def test_retry_after_pause_outlasts_the_quiet_period() -> None:
    gate, clock = slowed_gate()
    with request_scope("batch"):
        gate.record_response(
            "http://127.0.0.1/a",
            status="blocked",
            latency_s=0.2,
            http_status=429,
            retry_after="1200",
        )
        clock[0] = 700.0
        assert gate._limits("127.0.0.1") == (1, 1.0)
        async with gate.slot("http://127.0.0.1/a"):
            assert clock[0] == 1200  # the pause is obeyed in full
        # The quiet period counts from the end of the pause, not from the 429.
        clock[0] = 1799.0
        assert gate._limits("127.0.0.1") == (1, 1.0)
        clock[0] = 1800.0
        assert gate._limits("127.0.0.1") == (2, 0.5)


def test_retry_after_http_date_and_invalid_values() -> None:

    now = datetime(2026, 11, 15, tzinfo=UTC)
    assert retry_after_seconds(format_datetime(now + timedelta(seconds=20)), now=now) == 20
    for value in ("-1", "nan", "inf", "broken", ""):
        assert retry_after_seconds(value, now=now) == 0


async def test_bulk_spacing_and_robots_floor_are_shared_with_other_jobs() -> None:

    clock = [0.0]

    async def sleep(seconds: float) -> None:
        clock[0] += seconds

    gate = PolicyGate(
        Settings(policy_defaults=PolicySettings(allow_private_hosts=True)),
        clock=lambda: clock[0],
        sleep=sleep,
        random=lambda: 0,
    )
    starts = []
    for job in ("crawl", "batch", "crawl"):
        with request_scope(job):
            async with gate.slot("http://127.0.0.1/a"):
                starts.append(clock[0])
    assert starts == [0, 0.5, 1.0]
    gate.set_crawl_delay("http://127.0.0.1/a", 3)
    with request_scope("batch"):
        async with gate.slot("http://127.0.0.1/b"):
            assert clock[0] == 4


@pytest.mark.slow
async def test_explicit_home_and_machine_caps_survive_adaptive_ramp(tmp_path: Path) -> None:

    (tmp_path / "machine-policy.toml").write_text(
        '[[policy]]\nhost="127.0.0.1"\nmax_concurrency=1\nmin_interval_s=0.03\n', encoding="utf-8"
    )
    gate = PolicyGate(
        Settings(
            policy_defaults=PolicySettings(
                allow_private_hosts=True, default_min_interval_s=0, default_jitter_s=0
            )
        ),
        random=lambda: 0,
    )
    with request_scope("crawl"):
        for _ in range(30):
            gate.record_response("http://127.0.0.1/a", status="ok", latency_s=0.1)
        active = 0
        peak = 0

        async def fetch() -> None:
            nonlocal active, peak
            async with gate.slot("http://127.0.0.1/a"):
                active += 1
                peak = max(active, peak)
                await asyncio.sleep(0.03)
                active -= 1

        await asyncio.gather(*(fetch() for _ in range(3)))
    assert peak == 1


async def test_batch_observes_engine_retry_after_without_counting_cached_results(
    tmp_path: Path,
) -> None:

    clock = [0.0]
    starts: list[float] = []

    async def sleep(seconds: float) -> None:
        clock[0] += seconds

    def respond(request: httpx.Request) -> httpx.Response:
        starts.append(clock[0])
        return httpx.Response(429, headers={"Retry-After": "12"})

    settings = Settings(policy_defaults=PolicySettings(allow_private_hosts=True))
    gate = PolicyGate(settings, clock=lambda: clock[0], sleep=sleep, random=lambda: 0)
    cache = SQLiteCache(tmp_path / "cache.db")
    async with Engine(
        settings,
        cache=cache,
        gate=gate,
        direct=DirectClient(gate, transport=httpx.MockTransport(respond)),
    ) as engine:
        for path in ("first.txt", "second.txt", "second.txt"):
            documents = await batch_scrape(
                engine,
                BatchRequest(urls=(f"http://127.0.0.1/{path}",), cwd=str(tmp_path)),
                settings,
            )
            assert documents[0].status == "blocked"
    assert starts == [0, 12]


def no_browser(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """A failed adapter endpoint makes the router read the page; never the real one here."""

    async def launch() -> None:
        raise RuntimeError("unit tests never open a real page")

    monkeypatch.setattr(engine.browser, "_launch", launch)


@pytest.mark.parametrize(
    "url", ["http://127.0.0.1/slow.txt", "https://www.npmjs.com/package/synthetic"]
)
async def test_timeout_feedback_slows_next_batch_start(
    tmp_path: Path, url: str, monkeypatch: pytest.MonkeyPatch
) -> None:

    clock = [0.0]
    starts: list[float] = []

    async def sleep(seconds: float) -> None:
        clock[0] += seconds

    def respond(request: httpx.Request) -> httpx.Response:
        starts.append(clock[0])
        raise httpx.ReadTimeout("timeout")

    settings = Settings(policy_defaults=PolicySettings(allow_private_hosts=True))
    gate = PolicyGate(settings, clock=lambda: clock[0], sleep=sleep, random=lambda: 0)
    async with Engine(
        settings, gate=gate, direct=DirectClient(gate, transport=httpx.MockTransport(respond))
    ) as engine:
        no_browser(engine, monkeypatch)
        for _ in range(2):
            # fresh: a timed-out address is otherwise answered from memory for two minutes
            # (engine/ladder/recent_failures.py); this test is about the host's pacing.
            documents = await batch_scrape(
                engine,
                BatchRequest(urls=(url,), cwd=str(tmp_path), options=ScrapeOptions(fresh=True)),
                settings,
            )
            assert documents[0].block and documents[0].block.kind == "timeout"
    assert starts == [0, 1]
    host = "registry.npmjs.org" if "npmjs.com" in url else urlsplit(url).hostname
    assert gate._throttle.limits(host) == (1, 2)


@pytest.mark.slow
async def test_bulk_queue_wait_does_not_exhaust_page_timeout(tmp_path: Path) -> None:
    settings = Settings(
        policy_defaults=PolicySettings(allow_private_hosts=True),
        policy=(HostPolicy(host="127.0.0.1", min_interval_s=0.5 * SLOW_MACHINE),),
    )
    gate = PolicyGate(settings, random=lambda: 0)
    async with Engine(
        settings,
        gate=gate,
        direct=DirectClient(
            gate,
            transport=httpx.MockTransport(
                lambda _: httpx.Response(200, text="queued page content")
            ),
        ),
    ) as engine:
        # The second URL waits 0.5 s for its turn on the host (the bulk interval), longer
        # than the page timeout: it must still be read. 0.4 s and not less, because the
        # timeout runs on the real clock and 0.1 s was missed on loaded machines and once
        # in CI; any value under the 0.5 s wait proves the same thing.
        request = BatchRequest(
            urls=("http://127.0.0.1/a.txt", "http://127.0.0.1/b.txt"),
            cwd=str(tmp_path),
            options={"timeout_s": 0.4 * SLOW_MACHINE},
        )
        documents = await batch_scrape(engine, request, settings)
    assert [doc.status for doc in documents] == ["ok", "ok"]


async def test_single_scrape_keeps_explicit_home_pacing_override() -> None:
    clock = [0.0]

    async def sleep(seconds: float) -> None:
        clock[0] += seconds

    gate = PolicyGate(
        Settings(
            policy_defaults=PolicySettings(allow_private_hosts=True),
            policy=(HostPolicy(host="127.0.0.1", min_interval_s=0.1, max_concurrency=4),),
        ),
        clock=lambda: clock[0],
        sleep=sleep,
        random=lambda: 0,
    )
    for _ in range(2):
        async with gate.slot("http://127.0.0.1/a"):
            pass
    assert clock[0] == 0.1


async def test_prior_crawl_delay_does_not_change_single_scrape_pacing() -> None:
    clock = [0.0]

    async def sleep(seconds: float) -> None:
        clock[0] += seconds

    gate = PolicyGate(
        Settings(
            policy_defaults=PolicySettings(allow_private_hosts=True),
            policy=(HostPolicy(host="127.0.0.1", min_interval_s=0.1),),
        ),
        clock=lambda: clock[0],
        sleep=sleep,
        random=lambda: 0,
    )
    gate.set_crawl_delay("http://127.0.0.1/a", 30)
    for _ in range(2):
        async with gate.slot("http://127.0.0.1/a"):
            pass
    assert clock[0] == 0.1


def test_adaptive_hard_caps_are_part_of_daemon_policy_identity() -> None:
    implicit = Settings(policy_defaults=PolicySettings(allow_private_hosts=True))
    explicit = Settings(
        policy_defaults=PolicySettings(
            allow_private_hosts=True, default_min_interval_s=1, default_max_concurrency=2
        )
    )
    assert implicit.policy_hash != explicit.policy_hash
    restricted = Settings(crawl={"max_host_concurrency": 1, "min_host_interval_s": 2})
    assert restricted.policy_hash != Settings().policy_hash


async def test_live_bulk_caps_reload_without_discarding_backoff(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    config = tmp_path / "config.toml"
    config.write_text("[policy_defaults]\nallow_private_hosts=true\n", encoding="utf-8")
    gate = PolicyGate(Settings())
    with request_scope("crawl"):
        for _ in range(20):
            gate.record_response("http://127.0.0.1/a", status="ok", latency_s=1)
        assert gate._limits("127.0.0.1") == (4, 0.25)
        config.write_text(
            "[policy_defaults]\nallow_private_hosts=true\n"
            "[crawl]\nmax_host_concurrency=1\nmin_host_interval_s=2\n",
            encoding="utf-8",
        )
        assert (await gate.allows("http://127.0.0.1/a")).allowed
        assert gate._limits("127.0.0.1") == (1, 2)
        gate.record_response("http://127.0.0.1/a", status="blocked", latency_s=1)
        config.write_text("[policy_defaults]\nallow_private_hosts=true\n", encoding="utf-8")
        assert (await gate.allows("http://127.0.0.1/a")).allowed
        assert gate._limits("127.0.0.1") == (1, 4)


async def test_explicit_defaults_remain_bulk_caps() -> None:
    clock = [0.0]

    async def sleep(seconds: float) -> None:
        clock[0] += seconds

    gate = PolicyGate(
        Settings(
            policy_defaults=PolicySettings(
                allow_private_hosts=True, default_min_interval_s=3, default_max_concurrency=1
            )
        ),
        clock=lambda: clock[0],
        sleep=sleep,
        random=lambda: 0,
    )
    with request_scope("crawl"):
        for _ in range(30):
            gate.record_response("http://127.0.0.1/a", status="ok", latency_s=1)
        for _ in range(2):
            async with gate.slot("http://127.0.0.1/a"):
                pass
        assert clock[0] == 3
        assert gate._limits("127.0.0.1")[0] == 1


async def test_adapter_aliases_share_endpoint_retry_after(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = [0.0]
    starts: list[float] = []

    async def sleep(seconds: float) -> None:
        clock[0] += seconds

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "registry.npmjs.org"
        starts.append(clock[0])
        return httpx.Response(429, headers={"Retry-After": "12"})

    settings = Settings(policy_defaults=PolicySettings(allow_private_hosts=True))
    gate = PolicyGate(settings, clock=lambda: clock[0], sleep=sleep, random=lambda: 0)
    async with Engine(
        settings,
        gate=gate,
        direct=DirectClient(gate, transport=httpx.MockTransport(respond)),
        endpoints=EndpointCooldown(clock=lambda: clock[0]),
    ) as engine:
        no_browser(engine, monkeypatch)

        async def read(host: str, package: str = "synthetic") -> None:
            docs = await batch_scrape(
                engine,
                BatchRequest(urls=(f"https://{host}/package/{package}",), cwd=str(tmp_path)),
                settings,
            )
            assert docs[0].http_status == 429

        await read("www.npmjs.com")
        # The alias shares the endpoint: inside the Retry-After window it is not asked at
        # all, and the page still reports the 429.
        await read("npmjs.com")
        assert starts == [0]
        clock[0] = 12.0
        await read("npmjs.com", "another")  # a page that is not in the document cache
    assert starts == [0, 12]
    assert gate._throttle.limits("registry.npmjs.org") == (1, 2)


async def test_api_probe_limit_is_not_a_site_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Large JSON outlasts the API probe's own limit; that must not slow the whole host."""
    clock = [0.0]

    async def sleep(seconds: float) -> None:
        clock[0] += seconds

    async def large_json(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(1)  # still arriving when the probe gives up
        return httpx.Response(200, json={"count": 1})

    async def page(url: str, *args: object) -> ScrapeResult:
        doc = Document(url=url, final_url=url, status="ok", fetched_at=datetime.now(UTC))
        return ScrapeResult(doc)

    monkeypatch.setattr(api_data, "PROBE_S", 0.15)
    settings = Settings(policy_defaults=PolicySettings(allow_private_hosts=True))
    gate = PolicyGate(settings, clock=lambda: clock[0], sleep=sleep, random=lambda: 0)
    async with Engine(settings, gate=gate) as engine:
        await engine._api_data.client.close()
        engine._api_data.client = DirectClient(
            gate, transport=httpx.MockTransport(large_json), public_html=True, data_only=True
        )
        monkeypatch.setattr(engine.public, "tiers", page)
        urls = tuple(f"https://api.example.test/v1/items?year={y}" for y in (2009, 2010, 2011))
        docs = await batch_scrape(engine, BatchRequest(urls=urls, cwd=str(tmp_path)), settings)
    assert [doc.status for doc in docs] == ["ok", "ok", "ok"]
    # Three recorded timeouts would leave (1, 4.0): one request every 4 s, then every 8 s.
    assert gate._throttle.limits("api.example.test") == (2, 0.5)
