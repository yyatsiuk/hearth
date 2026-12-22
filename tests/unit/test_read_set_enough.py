"""An evidence call that holds enough readings returns (docs/DESIGN.md section 10)."""

import asyncio

import pytest

from hearth.answers.evidence.early_reads import EarlyReadSet
from hearth.answers.evidence.read_set import ReadSet
from hearth.answers.evidence.sources import receipt
from hearth.config import EvidenceEnoughSettings, EvidenceSparesSettings, Settings
from hearth.daemon import evidence as daemon_evidence
from hearth.models import SearchResponse, SearchResult
from hearth.tools.requests import ENOUGH_HEADER, SPARES_HEADER
from tests.support.jumping_clock import clock, elapsed, jumping_clock  # noqa: F401 - a fixture
from tests.unit.test_read_set import Engine, Script, urls
from tests.unit.test_read_set_spares import words

pytestmark = pytest.mark.usefixtures("jumping_clock")

# No spares beside slow pages: these tests are about when the call returns.
KEEP_TWO = EvidenceSparesSettings(after_s=0, pending_after_s=0, keep_first=2)


def call(
    engine: Engine,
    names: list[str],
    enough: int | None,
    wait_s: float = 2.0,
    later_s: float = 0,
    first_s: float = 0,
    pages: int = 5,
    spares: EvidenceSparesSettings = KEEP_TWO,
) -> ReadSet:
    now = asyncio.get_running_loop().time()
    return ReadSet(
        engine,
        names,
        pages=pages,
        deadline=now + wait_s,
        prefer_until=now + 0.01,
        spares=spares,
        enough=EvidenceEnoughSettings(readings=enough, later_kept_s=later_s, first_kept_s=first_s)
        if enough
        else None,
    )


async def test_the_call_returns_with_three_readings_once_the_first_two_have_ended() -> None:
    names = urls(5)
    slow = Script(render_s=1.5)  # back long after the others, before the deadline
    engine = Engine(
        {**{name: Script(render_s=0.05) for name in names[:3]}, **dict.fromkeys(names[3:], slow)}
    )
    began = clock()
    pages = await call(engine, names, enough=3).read()
    took = elapsed(began)
    # Three readings at 0.05 s: the call does not wait for the two slow pages.
    assert took < 0.4, took
    assert words(pages) == ["Rendered", "Rendered", "Rendered", "enough_sources", "enough_sources"]
    response = SearchResponse(
        query="fixture", results=tuple(SearchResult(url=url, title=url) for url in names)
    )
    footer = receipt(response, [p.document for p in pages if p.document is not None])
    assert "not waited for" in footer
    assert "timeout" not in footer and "reader wait" not in footer


async def test_without_enough_the_call_waits_for_five_readings() -> None:
    names = urls(5)
    scripts = {name: Script(render_s=0.05) for name in names[:3]}
    engine = Engine({**scripts, **dict.fromkeys(names[3:], Script(render_s=0.3))})
    began = clock()
    pages = await call(engine, names, enough=None).read()
    assert elapsed(began) >= 0.3
    assert words(pages) == ["Rendered"] * 5


async def test_enough_readings_still_wait_for_the_first_two_results() -> None:
    names = urls(5)
    engine = Engine(
        {
            names[0]: Script(render_s=0.4),  # the first result is slow but comes
            names[1]: Script(render_s=0.05),
            names[2]: Script(render_s=0.05),
            names[3]: Script(render_s=0.05),
            names[4]: Script(render_s=None),
        }
    )
    began = clock()
    pages = await call(engine, names, enough=3).read()
    took = elapsed(began)
    assert 0.4 <= took < 0.8, took
    assert words(pages) == ["Rendered", "Rendered", "Rendered", "Rendered", "enough_sources"]


async def test_plain_readings_in_hand_after_the_window_count_toward_enough() -> None:
    names = urls(5)
    plain = Script(render_s=None, plain_s=0.05)  # never renders; its plain reading stands in
    engine = Engine(
        {**dict.fromkeys(names[:3], plain), **dict.fromkeys(names[3:], Script(render_s=None))}
    )
    began = clock()
    pages = await call(engine, names, enough=3).read()
    assert elapsed(began) < 0.4
    assert words(pages) == ["Plain", "Plain", "Plain", "enough_sources", "enough_sources"]


async def test_the_second_result_is_kept_only_for_later_kept_s_once_enough_are_read() -> None:
    names = urls(5)
    scripts = {name: Script(render_s=0.05) for name in names[2:]}
    engine = Engine({names[0]: Script(render_s=0.05), names[1]: Script(render_s=1.0), **scripts})
    began = clock()
    pages = await call(engine, names, enough=3, later_s=0.3).read()
    took = elapsed(began)
    # Four readings at 0.05 s; the second result is given up 0.3 s into its read, not
    # waited for to 1 s.
    assert 0.3 <= took < 0.6, took
    assert words(pages) == ["Rendered", "enough_sources", "Rendered", "Rendered", "Rendered"]


@pytest.mark.slow
async def test_the_first_result_is_waited_for_until_the_deadline() -> None:
    names = urls(5)
    scripts = {name: Script(render_s=0.05) for name in names[1:]}
    engine = Engine({names[0]: Script(render_s=0.7), **scripts})
    began = clock()
    pages = await call(engine, names, enough=3, later_s=0.1).read()
    assert elapsed(began) >= 0.7
    assert words(pages)[0] == "Rendered"


@pytest.mark.slow
async def test_a_later_kept_result_is_not_given_up_without_enough_readings() -> None:
    names = urls(5)
    scripts = {name: Script(render_s=0.05, status="blocked") for name in names[2:]}
    engine = Engine({names[0]: Script(render_s=0.05), names[1]: Script(render_s=0.5), **scripts})
    pages = await call(engine, names, enough=3, later_s=0.1).read()
    # Two readings only: the slow second result is waited for past later_kept_s.
    assert words(pages)[:2] == ["Rendered", "Rendered"]


async def test_the_first_result_is_waited_for_only_first_kept_s_once_enough_are_read() -> None:
    names = urls(5)
    scripts = {name: Script(render_s=0.05) for name in names[1:]}
    engine = Engine({names[0]: Script(render_s=None), **scripts})
    began = clock()
    pages = await call(engine, names, enough=3, first_s=0.3).read()
    took = elapsed(began)
    assert 0.3 <= took < 0.6, took
    assert words(pages) == ["enough_sources", "Rendered", "Rendered", "Rendered", "Rendered"]


async def test_the_first_result_is_not_given_up_while_the_third_is_still_coming() -> None:
    names = urls(5)
    scripts = {name: Script(render_s=0.05) for name in names}
    engine = Engine({**scripts, names[0]: Script(render_s=None), names[2]: Script(render_s=0.5)})
    began = clock()
    pages = await call(engine, names, enough=3, first_s=0.3).read()
    took = elapsed(began)
    assert 0.5 <= took < 0.8, took
    assert words(pages) == ["enough_sources", "Rendered", "Rendered", "Rendered", "Rendered"]


async def test_a_second_result_past_later_kept_s_does_not_hold_the_first() -> None:
    names = urls(5)
    scripts = {name: Script(render_s=0.05) for name in names[2:]}
    hung = dict.fromkeys(names[:2], Script(render_s=None))
    engine = Engine({**scripts, **hung})
    began = clock()
    pages = await call(engine, names, enough=3, first_s=0.3, later_s=0.2).read()
    took = elapsed(began)
    assert 0.3 <= took < 0.6, took
    assert words(pages)[:3] == ["enough_sources", "enough_sources", "Rendered"]


async def test_a_primary_listing_is_waited_for_only_first_kept_s_once_enough_are_read() -> None:
    names = urls(5)
    scripts = {name: Script(render_s=0.05) for name in names}
    engine = Engine({**scripts, names[3]: Script(render_s=None)})
    now = asyncio.get_running_loop().time()
    reads = EarlyReadSet(
        engine,
        pages=5,
        until=now + 2,
        prefer_s=0.01,
        most=5,
        spares=KEEP_TWO,
        enough=EvidenceEnoughSettings(first_kept_s=0.3),
    )
    reads.order(names, deadline=now + 2, preferred=frozenset({names[3]}))
    pages = await reads.read()
    took = elapsed(now)
    assert 0.3 <= took < 0.6, took
    assert words(pages) == ["Rendered", "Rendered", "Rendered", "enough_sources", "Rendered"]


async def test_a_first_result_past_first_kept_s_gets_a_spare_while_the_call_is_short() -> None:
    names = urls(3)
    scripts = {name: Script(render_s=0.05) for name in names[1:]}
    engine = Engine({names[0]: Script(render_s=None), **scripts})
    spares = EvidenceSparesSettings(after_s=0.1, keep_first=2)
    began = clock()
    pages = await call(engine, names, enough=3, first_s=0.3, pages=2, spares=spares).read()
    took = elapsed(began)
    # One reading of two until the first result's time is over; then the third result is read.
    assert 0.3 <= took < 0.6, took
    assert words(pages) == ["enough_sources", "Rendered", "Rendered"]


class _Request:
    def __init__(self, headers: dict[str, str]) -> None:
        self.headers = headers


class _Gate:
    settings = Settings()


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ({SPARES_HEADER: "1", ENOUGH_HEADER: "1"}, Settings().evidence_enough),
        ({SPARES_HEADER: "1"}, None),  # a client of 2026-11-19 waits for five, as before
        ({}, None),
    ],
)
def test_only_a_client_that_asks_gets_the_early_reply(
    headers: dict[str, str], expected: EvidenceEnoughSettings | None
) -> None:
    assert daemon_evidence._enough(_Request(headers), _Gate()) == expected  # type: ignore[arg-type]
