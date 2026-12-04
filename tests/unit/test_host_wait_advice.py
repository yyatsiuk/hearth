"""Timeout advice follows the part of the read that consumed the wall clock."""

from types import SimpleNamespace

import pytest

from hearth.daemon.batch import _expired
from hearth.engine import Engine
from hearth.models import ScrapeOptions
from hearth.policy.gate import PolicyGate
from hearth.reading import timing as read_timing
from hearth.reading.timing import ReadTiming
from tests.support.engine_defaults import NullCache

URL = "https://example-forum.com/page.txt"


async def test_scrape_timeout_in_host_queue_names_the_queue_and_suggests_waiting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = 0.0

    async def dns(host: str) -> tuple[str, ...]:
        return ("93.184.216.34",)

    async def timed_out(seconds: float) -> None:
        nonlocal now
        now += 29.9
        raise TimeoutError("Read timed out")

    monkeypatch.setattr(read_timing, "time", SimpleNamespace(monotonic=lambda: now))
    gate = PolicyGate(resolver=dns, clock=lambda: now, sleep=timed_out, random=lambda: 0)
    async with gate.slot(URL), Engine(gate=gate, cache=NullCache()) as engine:
        doc = await engine.scrape(URL, ScrapeOptions(timeout_s=30))
    assert doc.block and doc.block.kind == "timeout"
    assert "29.9 s" in doc.block.evidence and "host" in doc.block.evidence
    assert "page was never requested" in doc.block.evidence
    assert "Retry" in doc.block.suggestion and "batch" in doc.block.suggestion


@pytest.mark.parametrize(("host_s", "queue_advice"), [(29.9, True), (2, False)])
def test_batch_deadline_distinguishes_host_wait_from_other_work(
    monkeypatch: pytest.MonkeyPatch, host_s: float, queue_advice: bool
) -> None:
    now = 0.0
    monkeypatch.setattr(read_timing, "time", SimpleNamespace(monotonic=lambda: now))
    timing = ReadTiming()
    with timing.host.measure():
        now += host_s
    now = 30.0
    doc = _expired(URL, timing, started=True)
    assert doc.block and ("queue" in doc.block.suggestion) == queue_advice


@pytest.mark.parametrize(
    ("host_s", "site_s", "queue"), [(24.9, 2.4, True), (16.0, 3.0, True), (4, 20, False)]
)
def test_no_response_after_redirects_accounts_for_local_wait(
    monkeypatch: pytest.MonkeyPatch, host_s: float, site_s: float, queue: bool
) -> None:
    now = 0.0
    monkeypatch.setattr(read_timing, "time", SimpleNamespace(monotonic=lambda: now))
    timing = ReadTiming()
    with timing.host.measure():
        now += host_s
    with timing.site.measure():
        now += site_s
    now = 27.5
    timing.seen = "no_response"
    headline = timing.describe_timeout("Read timed out: the site sent no response")
    hint = read_timing.timeout_step(timing)
    assert ("waiting for hearth's turn on this host" in headline) is queue
    assert ("the site sent no response" in headline) is not queue
    assert ("fewer requests" in hint) is queue
