"""Pages read on the order the first engines give (docs/DESIGN.md section 10, Asked ahead)."""

import asyncio

import pytest

from hearth.answers.evidence.early_reads import EarlyReadSet
from hearth.config import EvidenceEnoughSettings, EvidenceSparesSettings
from hearth.engine.http_first.ahead import Ahead, AskedAhead
from hearth.models import ScrapeOptions
from tests.support.jumping_clock import clock, elapsed, jumping_clock  # noqa: F401 - a fixture
from tests.unit.test_read_set import Engine, Script, urls

NO_SPARES = EvidenceSparesSettings(after_s=0, pending_after_s=0, extra=0, keep_first=2)
jumping = pytest.mark.usefixtures("jumping_clock")


def reads_of(engine: Engine, *, prefer_s: float = 0.1, readings: int = 3) -> EarlyReadSet:
    return EarlyReadSet(
        engine,
        pages=5,
        until=asyncio.get_running_loop().time() + 5,
        prefer_s=prefer_s,
        most=5,
        spares=NO_SPARES,
        enough=EvidenceEnoughSettings(readings=readings),
    )


@jumping
async def test_pages_of_a_settled_order_are_read_before_the_search_ends() -> None:
    names = urls(6)
    engine = Engine({name: Script(render_s=0.2) for name in names})
    reads = reads_of(engine)
    in_hand = asyncio.Event()
    watching = asyncio.create_task(reads.in_hand(in_hand, 0.6))
    began = clock()
    reads.expect(names)
    await asyncio.wait_for(in_hand.wait(), 2)
    assert engine.started == names[:5]
    assert elapsed(began) < 0.35
    reads.order(names, deadline=asyncio.get_running_loop().time() + 3, reply_after_s=0.6)
    pages = await reads.read()
    await watching
    assert engine.started == names[:5]  # nothing was asked twice
    assert [page.document is not None for page in pages][:5] == [True] * 5


@jumping
async def test_the_search_is_not_ended_while_one_of_the_first_three_is_still_read() -> None:
    names = urls(5)
    engine = Engine({n: Script(render_s=1.5 if n == names[1] else 0.1) for n in names})
    reads = reads_of(engine)
    in_hand = asyncio.Event()
    watching = asyncio.create_task(reads.in_hand(in_hand, 0.6))
    reads.expect(names)
    await asyncio.sleep(1.0)
    assert not in_hand.is_set()
    await asyncio.wait_for(in_hand.wait(), 2)
    watching.cancel()
    reads.abandon()


@jumping
async def test_the_final_order_decides_what_is_read_and_lower_pages_stay_as_spares() -> None:
    names = urls(8)
    engine = Engine({name: Script(render_s=0.3, plain_s=0.2) for name in names})
    reads = reads_of(engine, prefer_s=1)
    reads.expect(names[:5])
    await asyncio.sleep(0.25)  # every plain reading is in, no render has ended
    final = [names[5], names[0], names[6], names[1], names[7], names[2], names[3], names[4]]
    reads.order(final, deadline=asyncio.get_running_loop().time() + 3)
    # The three pages new to the first five all begin at once, beside the spares.
    await asyncio.sleep(0)
    assert engine.started == [*names[:5], names[5], names[6], names[7]]
    pages = await reads.read()
    assert engine.started == [*names[:5], names[5], names[6], names[7]]  # none asked twice
    assert reads.counts()["kept_lower"] == 3
    assert [page.document is not None for page in pages][:3] == [True] * 3


@jumping
@pytest.mark.parametrize(("failed", "shown"), [((), 5), ((5,), 5), ((5, 6), 5)])
async def test_a_lower_page_only_takes_the_place_of_one_that_failed(
    failed: tuple[int, ...], shown: int
) -> None:
    names = urls(8)
    scripts = {name: Script(render_s=0.3, plain_s=0.2) for name in names}
    for index in failed:
        scripts[names[index]] = Script(render_s=0.3, plain_s=0.2, status="error", plain_ok=False)
    # Every page is waited for, so that all of them are in when the call ends.
    reads = reads_of(Engine(scripts), prefer_s=1, readings=5)
    reads.expect(names[:5])
    await asyncio.sleep(0.4)
    final = [names[5], names[6], *names[:5], names[7]]
    reads.order(final, deadline=asyncio.get_running_loop().time() + 3)
    pages = await reads.read()
    read = [page.url for page in pages if page.document is not None and page.document.ok]
    assert len(read) == shown
    good = [url for url in final if names.index(url) not in failed]
    assert read == good[:shown]


@jumping
async def test_a_lower_page_that_needs_chrome_ends_with_the_order() -> None:
    names = urls(7)
    engine = Engine({name: Script(render_s=0.5, plain_s=0.1, plain_ok=False) for name in names})
    reads = reads_of(engine)
    reads.expect(names[:5])
    await asyncio.sleep(0.2)
    final = [names[5], names[6], *names[:5]]
    reads.order(final, deadline=asyncio.get_running_loop().time() + 3)
    await reads.read()
    assert "kept_lower" not in reads.counts()
    assert {names[3], names[4]} <= set(engine.cancelled)


@jumping
@pytest.mark.parametrize(("same", "ends"), [(True, 0.6), (False, 1.0)])
async def test_the_grace_counts_from_when_the_first_pages_were_known(
    same: bool, ends: float
) -> None:
    names = urls(5)
    # Three plain readings wait for the grace; the other pages never answer.
    plain = dict.fromkeys(names[:3], 0.1)
    engine = Engine({n: Script(render_s=None, plain_s=plain.get(n)) for n in names})
    reads = reads_of(engine, prefer_s=3)
    began = clock()
    reads.expect(names)
    await asyncio.sleep(0.4)
    final = names if same else [names[1], names[0], *names[2:]]
    reads.order(final, deadline=asyncio.get_running_loop().time() + 3, reply_after_s=0.6)
    await reads.read()
    assert elapsed(began) == pytest.approx(ends, abs=0.1)


def _asked(engine: "Asking") -> list[str]:
    return [url for url, _ in engine.asked]


class Asking(Engine):
    def __init__(self, names: list[str]) -> None:
        super().__init__({name: Script(render_s=0.1) for name in names})
        self.asked: list[tuple[str, Ahead]] = []

    def ask_ahead(self, url: str, options: ScrapeOptions) -> Ahead:
        ahead = Ahead(url)
        ahead.task = asyncio.create_task(asyncio.sleep(60, "late"))
        self.asked.append((url, ahead))
        return ahead


@jumping
async def test_only_one_page_a_host_is_asked_ahead_and_leftovers_end_with_the_call() -> None:
    names = [
        "https://one.example/a",
        "https://two.example/a",
        "https://two.example/b",
        "https://three.example/a",
        "https://four.example/a",
    ]
    engine = Asking(names)
    reads = reads_of(engine)
    reads.ask_ahead(names, names, top=4, most=5)
    # Which of two.example's pages will be wanted is not known: neither is asked.
    assert _asked(engine) == [names[0], names[3]]
    later = [names[3], "https://three.example/b", names[4], "https://five.example/a"]
    reads.ask_ahead(later, names, top=4, most=5)  # five.example's listing is off the question
    assert _asked(engine) == [names[0], names[3], names[4]]
    reads.order(names, deadline=asyncio.get_running_loop().time() + 3)
    await reads.read()
    await asyncio.sleep(0)
    assert all(ahead.task is not None and ahead.task.cancelled() for _, ahead in engine.asked)
    assert reads.counts()["asked_ahead"] == 3


@jumping
async def test_of_a_settled_order_the_fourth_and_fifth_page_are_only_asked_for() -> None:
    names = [f"https://{name}.example/" for name in ("a", "b", "c", "d", "e", "f")]
    engine = Asking(names)
    reads = reads_of(engine)
    reads.expect(names, ask_most=5)
    await asyncio.sleep(0)
    assert engine.started == names[:3]
    assert _asked(engine) == names[3:5]
    reads.abandon()
    reads.drop_asked()


@jumping
async def test_a_page_beside_a_better_one_of_its_host_is_not_asked_for() -> None:
    # The fourth shares its host with the first, whose request would wait a second behind it.
    names = [*(f"https://{name}.example/" for name in "abc"), "https://a.example/2"]
    names.append("https://e.example/")
    engine = Asking(names)
    reads = reads_of(engine)
    reads.expect(names, ask_most=5)
    await asyncio.sleep(0)
    assert engine.started == names[:3]
    assert _asked(engine) == [names[4]]
    reads.abandon()
    reads.drop_asked()


@jumping
async def test_a_settled_order_leaves_the_limit_on_agreed_pages() -> None:
    names = urls(9)
    reads = reads_of(Engine({name: Script() for name in names}))
    reads.expect(names[:5])
    reads.expect(names[3:8])
    assert reads.begun == 8
    assert not reads.begin(names[8])  # `most` is 5
    reads.abandon()


@jumping
async def test_the_first_pages_are_not_given_up_for_lower_ones() -> None:
    names = urls(8)
    # Two of the first pages are in, three still render; three lower pages are in as well.
    slow = {names[5], names[6], names[7]}
    engine = Engine({n: Script(render_s=0.8 if n in slow else 0.1) for n in names})
    reads = reads_of(engine)
    reads.expect(names[:5])
    await asyncio.sleep(0.2)
    final = [names[0], names[1], *names[5:8], *names[2:5]]
    reads.order(final, deadline=asyncio.get_running_loop().time() + 3)
    pages = await reads.read()
    read = [page.url for page in pages if page.document is not None and page.document.ok]
    assert names[5] in read and read == final[: len(read)]


@jumping
async def test_failed_lower_pages_use_up_no_replacement() -> None:
    names = urls(11)
    bad = Script(render_s=0.1, status="error")
    # Every first page and every lower one fails; only the last three can be read.
    engine = Engine({n: Script(render_s=0.1) if n in names[8:] else bad for n in names})
    reads = reads_of(engine)
    reads._spares = EvidenceSparesSettings(after_s=0, pending_after_s=0, extra=3, keep_first=2)
    reads.expect(names[:3])
    await asyncio.sleep(0)
    final = [*names[3:8], *names[:3], *names[8:]]
    reads.order(final, deadline=asyncio.get_running_loop().time() + 4)
    pages = await reads.read()
    read = [page.url for page in pages if page.document is not None and page.document.ok]
    assert reads.counts()["kept_lower"] == 3
    assert read == names[8:]


async def test_a_request_sent_ahead_is_taken_once() -> None:
    engine = Asking([])
    asked = AskedAhead(lambda url: engine.ask_ahead(url, ScrapeOptions()), 2)
    assert asked.begin("https://one.example/")
    assert not asked.begin("https://one.example/")
    assert asked.take("https://one.example/") is not None
    assert asked.take("https://one.example/") is None
    assert asked.begin("https://two.example/")
    assert not asked.begin("https://three.example/")  # the call's limit
    for task in asked.drop():
        task.cancel()
