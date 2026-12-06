"""Past the deadline: the first results still coming, and pages the caller named."""

import asyncio

import pytest

from hearth.answers.evidence.read_set import ReadSet
from hearth.config import EvidenceEnoughSettings, PolicySettings, Settings
from hearth.config.policy_files import HostPolicy
from hearth.models import BlockInfo, Document, ScrapeOptions
from hearth.policy.gate import PolicyGate
from hearth.reading.request_budget import RequestBudget, network_slot
from tests.support.fake_engine import page

pytestmark = pytest.mark.slow


HOST = "https://docs.example.com/"


class Timed:
    """Each page is read in its own time; `None` reads a page the site refuses."""

    def __init__(self, seconds: dict[str, float | None]) -> None:
        self.seconds = seconds

    async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
        took = self.seconds[url.removeprefix(HOST)]
        if took is None:
            return page(url, text="").model_copy(
                update={
                    "status": "blocked",
                    "block": BlockInfo(kind="http_403", evidence="403", suggestion="-"),
                }
            )
        await asyncio.sleep(took)
        return page(url, text="Read " + url)

    async def close(self) -> None:
        return None


async def read(engine: Timed, names: list[str], *, extend_s: float) -> tuple[list[str], float]:
    loop = asyncio.get_running_loop()
    now = loop.time()
    reads = ReadSet(
        engine,
        [HOST + name for name in names],
        pages=5,
        deadline=now + 0.5,
        prefer_until=now + 0.1,
        enough=EvidenceEnoughSettings(readings=3, later_kept_s=0.2),
        extend_s=extend_s,
    )
    pages = await reads.read()
    return [kind(p.document) for p in pages], loop.time() - now


def kind(document: Document | None) -> str:
    if document is None:
        return "-"
    if document.ok or document.block is None:
        return document.status
    return document.block.kind


async def test_the_call_waits_past_its_deadline_for_a_first_result_still_coming() -> None:
    names = ["1", "2", "3", "4", "5"]
    engine = Timed({"1": 0.8, "2": 0.02, "3": 0.02, "4": 0.02, "5": 3.0})
    statuses, took = await read(engine, names, extend_s=1.0)
    # Result 1 is read; the fifth, a straggler, is not waited for.
    assert statuses[0] == "ok" and statuses[4] == "timeout"
    assert 0.75 < took < 1.2


async def test_an_explicit_window_is_a_hard_limit() -> None:
    names = ["1", "2", "3", "4", "5"]
    engine = Timed({"1": 0.8, "2": 0.02, "3": 0.02, "4": 0.02, "5": 3.0})
    statuses, took = await read(engine, names, extend_s=0)
    assert statuses[0] == "timeout" and took < 0.7


async def test_a_lower_ranked_straggler_extends_nothing() -> None:
    names = ["1", "2", "3", "4", "5"]
    engine = Timed({"1": 0.02, "2": 0.02, "3": None, "4": 3.0, "5": 3.0})
    statuses, took = await read(engine, names, extend_s=1.0)
    assert statuses[:3] == ["ok", "ok", "http_403"] and took < 0.7


class Paced:
    """Reads through the real host gate: one start at a time, `spacing_s` apart."""

    def __init__(self, spacing_s: float, refused: frozenset[str] = frozenset()) -> None:
        rule = HostPolicy(host="docs.example.com", min_interval_s=spacing_s, max_concurrency=1)
        self.refused = refused
        self.gate = PolicyGate(
            Settings(
                policy=[rule],
                policy_defaults=PolicySettings(allow_private_hosts=True, default_jitter_s=0),
            )
        )

    async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
        options = options or ScrapeOptions()
        try:
            async with (
                RequestBudget(options.budget_s, exclude_queue=False) as budget,
                network_slot(self.gate, url, budget=budget) as lease,
            ):
                await lease.acknowledge()
                with budget.timing.site.measure():
                    await asyncio.sleep(0.05)
        except TimeoutError:
            # The router's answer to a read that ran out of time (engine/router.py).
            return page(url, text="").model_copy(
                update={
                    "status": "error",
                    "block": BlockInfo(kind="timeout", evidence="timed out", suggestion="-"),
                }
            )
        if url in self.refused:
            return page(url, text="").model_copy(
                update={
                    "status": "blocked",
                    "block": BlockInfo(kind="http_403", evidence="403", suggestion="-"),
                }
            )
        return page(url, text="Read " + url)

    async def close(self) -> None:
        return None


async def test_every_named_page_is_asked_although_the_hosts_spacing_outlasts_the_window() -> None:
    names = [HOST + name for name in ("a", "b", "c", "d")]
    engine = Paced(0.6, refused=frozenset({names[3]}))
    loop = asyncio.get_running_loop()
    now = loop.time()
    reads = ReadSet(engine, names, pages=4, deadline=now + 0.5, prefer_until=now + 0.1, named=True)
    pages = await reads.read()
    took = loop.time() - now
    # Starts at 0, 0.6, 1.2 and 1.8 s, the last three after the 0.5 s window. The site's own
    # refusal of the fourth is reported as it is.
    assert [kind(p.document) for p in pages] == ["ok", "ok", "ok", "http_403"]
    assert 1.8 < took < 2.4


async def test_without_the_named_rule_the_hosts_spacing_leaves_pages_unasked() -> None:
    names = [HOST + name for name in ("a", "b", "c")]
    engine = Paced(0.6)
    now = asyncio.get_running_loop().time()
    reads = ReadSet(engine, names, pages=3, deadline=now + 0.5, prefer_until=now + 0.1)
    pages = await reads.read()
    assert [kind(p.document) for p in pages] == ["ok", "host_queue", "host_queue"]
