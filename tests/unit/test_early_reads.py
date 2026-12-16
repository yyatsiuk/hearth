"""Reads begun before the search is complete (docs/DESIGN.md section 10)."""

import asyncio

import pytest

from hearth.answers.evidence.early_reads import EarlyReadSet
from hearth.config import EvidenceEnoughSettings, EvidenceSparesSettings
from hearth.models import Document
from hearth.search.agreement import agreed
from hearth.search.fusion import EngineList
from hearth.search.parsing import RawResult
from tests.support.jumping_clock import clock, elapsed, jumping_clock  # noqa: F401 - a fixture
from tests.unit.test_read_set import Engine, Script, urls
from tests.unit.test_read_set_spares import words

pytestmark = pytest.mark.usefixtures("jumping_clock")

NO_SPARES = EvidenceSparesSettings(after_s=0, pending_after_s=0, extra=0, keep_first=2)


def early(engine: Engine, *, prefer_s: float = 0.2, most: int = 5, pages: int = 3) -> EarlyReadSet:
    now = asyncio.get_running_loop().time()
    return EarlyReadSet(
        engine, pages=pages, until=now + 2, prefer_s=prefer_s, most=most, spares=NO_SPARES
    )


async def test_a_page_begun_early_keeps_its_read_where_the_final_order_places_it() -> None:
    names = urls(4)
    engine = Engine({name: Script(render_s=0.2) for name in names})
    reads = early(engine)
    assert reads.begin(names[1])
    await asyncio.sleep(0.15)  # the search runs on
    loop = asyncio.get_running_loop()
    reads.order(names, deadline=loop.time() + 2)
    began = clock()
    pages = await reads.read()
    # Read once, from before the order: it is back 0.05 s after it, the others 0.2 s.
    assert engine.started == [names[1], names[0], names[2]]
    assert words(pages) == ["Rendered", "Rendered", "Rendered", "-"]
    assert pages[1].read_s is not None and pages[1].read_s < pages[0].read_s  # type: ignore[operator]
    assert elapsed(began) < 0.35
    assert reads.counts()["kept_early"] == 1


async def test_a_page_begun_early_that_the_order_puts_below_the_first_pages_is_given_up() -> None:
    names = urls(5)
    engine = Engine({name: Script(render_s=0.05 if name != names[4] else None) for name in names})
    reads = early(engine)
    reads.begin(names[4])
    await asyncio.sleep(0.01)  # its read has begun
    loop = asyncio.get_running_loop()
    reads.order(names, deadline=loop.time() + 2)
    pages = await reads.read()
    assert words(pages) == ["Rendered", "Rendered", "Rendered", "-", "-"]
    await asyncio.sleep(0.1)
    assert engine.cancelled == [names[4]] and reads.unwinding() == 0
    assert reads.counts() == {
        "started": 3,
        "spares": 0,
        "given_up": 0,
        "begun_early": 1,
        "kept_early": 0,
    }


async def test_a_page_found_under_another_address_of_the_same_page_keeps_its_read() -> None:
    names = urls(3)
    engine = Engine({name: Script(render_s=0.05) for name in names})
    reads = early(engine)
    reads.begin(names[0] + "?utm_source=engine")  # a copy of the first result's address
    loop = asyncio.get_running_loop()
    reads.order(names, deadline=loop.time() + 2)
    pages = await reads.read()
    assert engine.started == [names[0] + "?utm_source=engine", names[1], names[2]]
    # The reply names the result's own address.
    assert [page.url for page in pages] == names


async def test_the_preference_window_opens_with_the_first_read() -> None:
    names = urls(2)
    plain = Script(render_s=None, plain_s=0.02)
    engine = Engine(dict.fromkeys(names, plain))
    reads = early(engine, prefer_s=0.2, pages=2)
    reads.begin(names[0])
    reads.begin(names[1])
    await asyncio.sleep(0.25)  # the window has passed while the search ran
    loop = asyncio.get_running_loop()
    reads.order(names, deadline=loop.time() + 2)
    began = clock()
    pages = await reads.read()
    # The plain readings stand in at once: no new window from the end of the search.
    assert elapsed(began) < 0.1
    assert words(pages) == ["Plain", "Plain"]


async def test_at_most_most_pages_begin_early_and_none_after_the_order() -> None:
    names = urls(4)
    engine = Engine({name: Script(render_s=0.05) for name in names})
    reads = early(engine, most=2)
    assert reads.begin(names[0]) and reads.begin(names[1])
    assert not reads.begin(names[2])
    assert not reads.begin(names[0])  # already begun
    loop = asyncio.get_running_loop()
    reads.order(names, deadline=loop.time() + 2)
    assert not reads.begin(names[3])
    await reads.read()


async def test_reads_begun_early_end_when_the_search_fails() -> None:
    names = urls(2)
    engine = Engine({name: Script(render_s=None) for name in names})
    reads = early(engine)
    reads.begin(names[0])
    await asyncio.sleep(0.01)
    reads.abandon()
    await asyncio.sleep(0.1)
    assert engine.cancelled == engine.closed == [names[0]] and reads.unwinding() == 0


async def test_a_result_not_read_above_a_page_begun_early_is_shown_unread() -> None:
    """Documents pair with results by position, so no gap may come before a read."""
    names = urls(3)
    engine = Engine({name: Script(render_s=None) for name in names})
    reads = early(engine)
    reads.begin(names[2])
    await asyncio.sleep(0)  # its read has begun
    loop = asyncio.get_running_loop()
    # The search took the whole wait: nothing more is started.
    reads.order(names, deadline=loop.time() - 0.01)
    pages = await reads.read()
    assert engine.started == [names[2]]
    assert words(pages) == ["not_started", "not_started", "timeout"]


async def test_fast_reply_waits_for_first_rank_and_uses_available_plain_readings() -> None:
    names = urls(4)
    engine = Engine(
        {
            names[0]: Script(render_s=None, plain_s=0.15),
            names[1]: Script(render_s=None),
            names[2]: Script(render_s=None, plain_s=0.01),
            names[3]: Script(render_s=0.01),
        }
    )
    loop = asyncio.get_running_loop()
    reads = EarlyReadSet(
        engine,
        pages=4,
        until=loop.time() + 2,
        prefer_s=1.0,
        most=4,
        spares=NO_SPARES,
        enough=EvidenceEnoughSettings(),
    )
    reads.order(names, deadline=loop.time() + 2, reply_after_s=0.05)
    started = loop.time()
    pages = await reads.read()
    assert words(pages) == ["Plain", "enough_sources", "Plain", "Rendered"]
    assert loop.time() - started < 0.8


async def test_a_spare_in_hand_does_not_displace_a_requested_reading() -> None:
    names = urls(5)
    engine = Engine(
        {
            names[0]: Script(render_s=0.01),
            names[1]: Script(render_s=None),
            # Long enough that a stalled loop on a busy machine still ends the spare first.
            names[2]: Script(render_s=0.8),
            names[3]: Script(render_s=0.01),
            names[4]: Script(render_s=0.01),
        }
    )
    loop = asyncio.get_running_loop()
    reads = EarlyReadSet(
        engine,
        pages=4,
        until=loop.time() + 2,
        prefer_s=1,
        most=4,
        spares=EvidenceSparesSettings(after_s=0.02),
        enough=EvidenceEnoughSettings(),
    )
    reads.order(names, deadline=loop.time() + 2, reply_after_s=0.05)
    assert words(await reads.read()) == [
        "Rendered",
        "enough_sources",
        "Rendered",
        "Rendered",
        "Rendered",
    ]


def raw(*names: str) -> tuple[RawResult, ...]:
    return tuple(RawResult(url=f"https://example.com/{name}", title=name) for name in names)


def test_agreed_pages_are_in_the_first_places_of_enough_lists() -> None:
    lists = (
        EngineList("one", raw("a", "b", "c", "d")),
        EngineList("two", raw("d", "a", "e", "b")),
        EngineList("three", raw("f", "g", "h", "c")),
    )
    # a: 1st and 2nd; d: 4th and 1st (one top-three place); b: 2nd and 4th; c: 3rd and 4th.
    assert agreed(lists, top=3, engines=2) == ("https://example.com/a",)
    assert agreed(lists, top=4, engines=2) == tuple(
        f"https://example.com/{name}" for name in ("a", "d", "b", "c")
    )
    assert agreed(lists[:1], top=3, engines=2) == ()
    assert agreed(lists, top=3, engines=2, site="other.com") == ()


@pytest.mark.slow
async def test_labelled_value_shortcut_needs_independent_readings_and_no_contrary_listing() -> None:
    class Weights(Engine):
        async def _render(self, url: str, script: Script) -> Document:
            doc = await super()._render(url, script)
            kg = "120" if "rival" in url else "100"
            text = f"Maximum weight: {kg} kg."
            if "agree.test" in url:
                text = f"The vessel specification states a maximum weight of {kg} kg."
            return doc.model_copy(update={"markdown": text})

    for third, snippet, wait in (
        ("agree.test", "", False),
        ("mirror.test", "", True),
        ("rival.test", "", True),
        ("a.first.test", "", True),
        ("agree.test", "Maximum weight: 120 kg.", True),
    ):
        names = [
            f"https://{h}/ferry" for h in ("first.test", "record.test", third, "first.test/other")
        ]
        engine = Weights(
            {u: Script(render_s=0.16 if i == 1 else 0.01) for i, u in enumerate(names)}
        )
        loop = asyncio.get_running_loop()
        reads = EarlyReadSet(
            engine,
            pages=4,
            until=loop.time() + 1,
            prefer_s=0.4,
            most=4,
            spares=NO_SPARES,
            enough=EvidenceEnoughSettings(),
        )
        reads.order(
            names,
            deadline=loop.time() + 1,
            reply_after_s=0.04,
            question="What is the maximum weight of the ferry in kilograms?",
            snippets=(snippet,),
        )
        result = await reads.read()
        assert result[1].document is not None and result[1].document.ok == wait
