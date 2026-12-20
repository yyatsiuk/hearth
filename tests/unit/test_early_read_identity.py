"""A read begun early belongs to the address it was made for (docs/DESIGN.md section 10)."""

import asyncio

import pytest

from hearth.answers.evidence.early_reads import EarlyReadSet
from tests.support.jumping_clock import jumping_clock  # noqa: F401 - a fixture
from tests.unit.test_early_reads import early
from tests.unit.test_read_set import HOST, Engine, Script

pytestmark = pytest.mark.usefixtures("jumping_clock")

RENO = HOST + "trip?stop=Reno&stop=Boise"
BOISE = HOST + "trip?stop=Boise&stop=Reno"


async def _begin(reads: EarlyReadSet, *urls: str) -> None:
    assert all(reads.begin(url) for url in urls)
    await asyncio.sleep(0)  # the reads have begun


async def _read(reads: EarlyReadSet, order: list[str]) -> tuple[list[str], list[str]]:
    loop = asyncio.get_running_loop()
    reads.order(order, deadline=loop.time() + 2)
    pages = await reads.read()
    # Each reading is of the address it is listed under: what the reply quotes, and cites.
    return [p.url for p in pages], [p.document.markdown if p.document else "" for p in pages]


async def test_a_read_begun_for_one_order_of_a_repeated_parameter_is_not_the_other_orders() -> None:
    engine = Engine({RENO: Script(render_s=0.05), BOISE: Script(render_s=0.05)})
    reads = early(engine, pages=1)
    await _begin(reads, RENO)
    urls, texts = await _read(reads, [BOISE])
    assert urls == [BOISE] and texts == ["Rendered " + BOISE]
    assert engine.started == [RENO, BOISE]  # the early read was not kept for the other address


async def test_both_orders_of_a_repeated_parameter_begin_and_keep_their_own_reads() -> None:
    engine = Engine({RENO: Script(render_s=0.05), BOISE: Script(render_s=0.05)})
    reads = early(engine, pages=2)
    await _begin(reads, RENO, BOISE)
    urls, texts = await _read(reads, [BOISE, RENO])
    assert urls == [BOISE, RENO]
    assert texts == ["Rendered " + BOISE, "Rendered " + RENO]
    assert engine.started == [RENO, BOISE] and reads.counts()["kept_early"] == 2


@pytest.mark.parametrize(
    ("begun", "listed"),
    [
        (HOST + "guide", HOST + "guide.md"),  # a Markdown twin is not known to be the page
        (HOST + "guide.md", HOST + "guide"),
        (HOST + "guide", HOST + "guide/"),
        (HOST + "guide", HOST + "guide?ref=main"),
        (HOST + "guide", HOST + "guide#/north"),
    ],
)
async def test_an_address_that_may_show_other_content_does_not_take_the_early_read(
    begun: str, listed: str
) -> None:
    engine = Engine({begun: Script(render_s=0.05), listed: Script(render_s=0.05)})
    reads = early(engine, pages=1)
    await _begin(reads, begun)
    urls, texts = await _read(reads, [listed])
    assert urls == [listed] and texts == ["Rendered " + listed]
    assert engine.started == [begun, listed]


async def test_a_read_that_landed_on_the_listed_address_is_that_pages_read() -> None:
    old, new = HOST + "old", HOST + "new"
    engine = Engine({old: Script(render_s=0.05, final=new), new: Script(render_s=0.05)})
    reads = early(engine, pages=1)
    await _begin(reads, old)
    await asyncio.sleep(0.1)  # the early read has ended: it landed on `new`
    urls, texts = await _read(reads, [new])
    assert urls == [new] and texts == ["Rendered " + old]
    assert engine.started == [old]  # a confirmed redirect to the listed address is kept


async def test_a_read_that_may_still_redirect_is_not_assumed_to_land_on_the_listing() -> None:
    old, new = HOST + "old", HOST + "new"
    engine = Engine({old: Script(render_s=0.2, final=new), new: Script(render_s=0.05)})
    reads = early(engine, pages=1)
    await _begin(reads, old)
    await asyncio.sleep(0.01)  # still reading
    urls, texts = await _read(reads, [new])
    assert urls == [new] and texts == ["Rendered " + new]
    assert engine.started == [old, new]


async def test_speculation_skips_an_address_that_looks_like_a_read_already_begun() -> None:
    twin = HOST + "guide.md"
    engine = Engine({HOST + "guide": Script(render_s=0.05), twin: Script(render_s=0.05)})
    reads = early(engine, pages=1)
    assert reads.begin(HOST + "guide") and not reads.begin(twin)
    await asyncio.sleep(0)
    urls, texts = await _read(reads, [twin])  # listed first after all: read for itself
    assert urls == [twin] and texts == ["Rendered " + twin]
