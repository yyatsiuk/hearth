"""Timeout advice follows the part of the read that consumed the wall clock."""

from types import SimpleNamespace

import pytest

from hearth import read_timing
from hearth.daemon.batch import _expired
from hearth.engine import Engine
from hearth.models import ScrapeOptions
from hearth.policy import PolicyGate
from hearth.read_timing import ReadTiming
from tests.support.engine_defaults import NullCache

URL = "https://example-forum.com/page.txt"


async def test_scrape_timeout_in_host_queue_suggests_waiting_or_another_source(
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
    assert "host wait 29.9 s" in doc.block.evidence
    assert "another source" in doc.block.suggestion and "queue" in doc.block.suggestion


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
