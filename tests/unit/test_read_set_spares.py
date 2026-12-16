"""An evidence call's spares: the results below its first `pages` (docs/DESIGN.md section 10)."""

import asyncio
import re

import pytest

from hearth.answers.evidence import client as evidence_client
from hearth.answers.evidence.compose import render
from hearth.answers.evidence.read_set import REPLACE_MIN_S, ReadSet
from hearth.config import EvidenceSparesSettings
from hearth.daemon import evidence as daemon_evidence
from hearth.models import SearchResponse, SearchResult
from hearth.tools.requests import (
    EvidenceAnswer,
    EvidenceRead,
    EvidenceReadRequest,
    EvidenceRequest,
    SearchRequest,
)
from hearth.tools.service_errors import ServiceError
from tests.support.jumping_clock import clock, elapsed, jumping_clock  # noqa: F401 - a fixture
from tests.support.platform import ABSOLUTE_CWD
from tests.unit.test_read_set import Engine, Script, urls

pytestmark = pytest.mark.usefixtures("jumping_clock")

# Spares this early keep the tests fast; the shipped defaults are on EvidenceSparesSettings.
QUICK = EvidenceSparesSettings(after_s=0.1, running=2, extra=3, keep_first=0)


def call(
    engine: Engine,
    names: list[str],
    *,
    wait_s: float = 3.0,
    prefer_s: float = 2.0,
    spares: EvidenceSparesSettings = QUICK,
    pages: int = 3,
) -> ReadSet:
    now = asyncio.get_running_loop().time()
    return ReadSet(
        engine,
        names,
        pages=pages,
        deadline=now + wait_s,
        prefer_until=now + prefer_s,
        spares=spares,
    )


def words(pages: tuple) -> list[str]:  # type: ignore[type-arg]
    """How each result came out: its reading's first word, or why it has none."""
    out = []
    for read in pages:
        document = read.document
        if document is None:
            out.append("-")
        elif document.ok:
            out.append(document.markdown.split()[0])
        else:
            out.append(document.block.kind if document.block else document.status)
    return out


async def test_a_page_that_fails_gives_its_place_to_the_next_result_at_once() -> None:
    names = urls(5)
    engine = Engine(
        {
            names[0]: Script(render_s=0.05),
            names[1]: Script(render_s=0.05, status="blocked"),
            names[2]: Script(render_s=0.05),
            names[3]: Script(render_s=0.05),
            names[4]: Script(),
        }
    )
    began = clock()
    pages = await call(engine, names).read()
    assert elapsed(began) < 0.3
    # The blocked page keeps its own (failed) reading; the fourth result takes its place.
    assert engine.started == names[:4]
    assert words(pages) == ["Rendered", "blocked", "Rendered", "Rendered", "-"]


async def test_a_page_with_nothing_in_hand_gets_a_spare_and_is_given_up_once_enough_are_read() -> (
    None
):
    names = urls(5)
    engine = Engine(
        {
            names[0]: Script(render_s=0.05),
            names[1]: Script(render_s=None),  # never renders, no plain reading
            names[2]: Script(render_s=0.05),
            names[3]: Script(render_s=0.05),
            names[4]: Script(),
        }
    )
    reads = call(engine, names)
    began = clock()
    pages = await reads.read()
    took = elapsed(began)
    # The spare starts at 0.1 s beside the slow page and is read 0.05 s later; the call
    # returns then with three readings, long before its 3 s deadline.
    assert 0.1 <= took < 0.35, took
    assert engine.started == names[:4]
    assert words(pages) == ["Rendered", "enough_sources", "Rendered", "Rendered", "-"]
    assert reads.counts() == {"started": 4, "spares": 1, "given_up": 1}
    # The slow read was cancelled at the reply and its page closes moments later.
    await asyncio.sleep(0.1)
    assert engine.cancelled == engine.closed == [names[1]] and reads.unwinding() == 0


async def test_a_page_whose_plain_request_is_on_its_way_gets_no_spare_until_it_fails() -> None:
    names = urls(5)
    engine = Engine(
        {
            names[0]: Script(render_s=0.05),
            names[1]: Script(render_s=None, plain_s=0.3, plain_ok=False),  # declines at 0.3 s
            names[2]: Script(render_s=0.15, plain_s=0.02),  # the call looks again at 0.15 s
            names[3]: Script(render_s=0.05),
            names[4]: Script(),
        }
    )
    reads = call(engine, names)
    task = asyncio.create_task(reads.read())
    await asyncio.sleep(0.2)
    # Past `after_s` (0.1 s), but its plain request may still answer for it: no spare yet.
    assert engine.started == names[:3]
    pages = await task
    # Declined at 0.3 s: a spare at once, read 0.05 s later.
    assert engine.started == names[:4]
    assert words(pages) == ["Rendered", "enough_sources", "Rendered", "Rendered", "-"]


async def test_a_page_whose_plain_request_is_still_on_its_way_gets_a_spare_later() -> None:
    names = urls(5)
    engine = Engine(
        {
            names[0]: Script(render_s=0.05),
            names[1]: Script(render_s=None, plain_s=5.0),  # its plain request never answers
            names[2]: Script(render_s=0.05),
            names[3]: Script(render_s=0.05),
            names[4]: Script(),
        }
    )
    later = EvidenceSparesSettings(after_s=0.3, pending_after_s=0.6, extra=3, keep_first=0)
    began = clock()
    pages = await call(engine, names, spares=later).read()
    # No spare at 0.3 s; at 0.6 s one beside it, read at 0.65 s, and the call returns.
    assert 0.6 <= elapsed(began) < 1.2
    assert engine.started == names[:4]
    assert words(pages) == ["Rendered", "enough_sources", "Rendered", "Rendered", "-"]


async def test_a_page_with_a_plain_reading_in_hand_gets_no_spare_and_stands_in_at_the_return() -> (
    None
):
    names = urls(6)
    engine = Engine(
        {
            names[0]: Script(render_s=None, plain_s=0.02),  # a plain reading, no render
            names[1]: Script(render_s=None),  # nothing at all: a spare beside it
            names[2]: Script(render_s=0.05),
            names[3]: Script(render_s=0.05),
            names[4]: Script(),
            names[5]: Script(),
        }
    )
    # A plain request still on its way would get a spare at 0.2 s; one that answered does not.
    soon = EvidenceSparesSettings(after_s=0.1, pending_after_s=0.2, extra=3, keep_first=0)
    began = clock()
    pages = await call(engine, names, prefer_s=0.3, spares=soon).read()
    # At the window the plain reading stands in: with the spare's, three pages are in hand.
    assert 0.3 <= elapsed(began) < 0.45
    # One spare only (for the second result); the first stands in rather than being given up.
    assert engine.started == names[:4]
    assert words(pages) == ["Plain", "enough_sources", "Rendered", "Rendered", "-", "-"]


async def test_enough_readings_before_the_window_stand_the_plain_ones_in_and_return() -> None:
    names = urls(3)
    engine = Engine(
        {
            names[0]: Script(render_s=None, plain_s=0.02),  # a plain reading, no render
            names[1]: Script(render_s=0.2),  # slow: a spare beside it at 0.1 s
            names[2]: Script(render_s=0.05),  # the spare, read at 0.15 s
        }
    )
    began = clock()
    pages = await call(engine, names, pages=2, prefer_s=2.0).read()
    # Two renders in hand at 0.2 s, long before the 2 s window: the call returns, and the
    # plain reading in hand stands in rather than being given up.
    assert elapsed(began) < 0.4
    assert words(pages) == ["Plain", "Rendered", "Rendered"]


@pytest.mark.slow
async def test_the_first_results_kept_are_never_given_up_and_get_no_spare() -> None:
    names = urls(5)
    scripts = {
        names[0]: Script(render_s=0.4),  # slow, but kept: the call waits for it
        names[1]: Script(render_s=0.05),
        names[2]: Script(render_s=None),  # slow and not kept: a spare replaces it
        names[3]: Script(render_s=0.05),
        names[4]: Script(render_s=0.05),
    }
    kept = EvidenceSparesSettings(after_s=0.1, running=2, extra=3, keep_first=2)
    engine = Engine(scripts)
    began = clock()
    pages = await call(engine, names, spares=kept).read()
    took = elapsed(began)
    assert 0.4 <= took < 0.6, took
    # A spare beside the third result only, not beside the first.
    assert engine.started == names[:4]
    assert words(pages) == ["Rendered", "Rendered", "enough_sources", "Rendered", "-"]

    # The same pages without the rule: the first result is given up for a spare.
    engine = Engine(scripts)
    pages = await call(engine, names).read()
    assert words(pages) == ["enough_sources", "Rendered", "enough_sources", "Rendered", "Rendered"]


@pytest.mark.slow
async def test_no_spare_is_started_once_enough_readings_wait_only_for_a_kept_result() -> None:
    names = urls(5)
    engine = Engine(
        {
            names[0]: Script(render_s=1.2),  # kept: the call waits for it
            names[1]: Script(render_s=0.3),  # slow at 0.2 s: the third result beside it
            names[2]: Script(render_s=0.3),  # slow at 0.4 s: the fourth result beside it
            names[3]: Script(render_s=None),  # slow at 0.6 s, with two readings in hand
            names[4]: Script(),
        }
    )
    kept = EvidenceSparesSettings(after_s=0.2, running=2, extra=3, keep_first=1)
    pages = await call(engine, names, pages=2, spares=kept).read()
    assert engine.started == names[:4]
    assert words(pages) == ["Rendered", "Rendered", "Rendered", "enough_sources", "-"]


async def test_spares_running_at_once_and_results_started_per_call_are_capped() -> None:
    names = urls(10)
    engine = Engine({url: Script(render_s=None) for url in names})
    caps = EvidenceSparesSettings(after_s=0.1, running=2, extra=3, keep_first=0)
    reads = call(engine, names, wait_s=2.0, spares=caps)
    task = asyncio.create_task(reads.read())
    await asyncio.sleep(0.4)
    # Three pages and two spares beside the first two; none beside the third (two running),
    # nor beside the spares once they are slow themselves.
    assert engine.started == names[:5]
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert reads.counts()["spares"] == 2

    # Failed pages are replaced while results last, up to `extra` beyond the pages.
    failing = Engine({url: Script(render_s=0.02, status="error") for url in names})
    pages = await call(failing, names, spares=caps).read()
    assert failing.started == names[:6]
    assert words(pages) == ["error"] * 6 + ["-"] * 4


@pytest.mark.slow
async def test_nothing_is_started_with_too_little_time_left() -> None:
    names = urls(4)
    engine = Engine(
        {
            names[0]: Script(render_s=0.05, status="blocked"),
            names[1]: Script(render_s=None),
            names[2]: Script(render_s=0.05),
            names[3]: Script(),
        }
    )
    wait_s = REPLACE_MIN_S - 0.3
    began = clock()
    pages = await call(engine, names, wait_s=wait_s, prefer_s=0.5).read()
    # Neither the blocked page nor the slow one is replaced: the call runs to its deadline.
    assert wait_s - 0.05 < elapsed(began) < wait_s + 0.05
    assert engine.started == names[:3]
    assert words(pages) == ["blocked", "timeout", "Rendered", "-"]


async def test_no_extra_results_reads_only_the_first_pages_as_before() -> None:
    names = urls(4)
    engine = Engine(
        {
            names[0]: Script(render_s=0.05, status="blocked"),
            names[1]: Script(render_s=0.3),
            names[2]: Script(render_s=0.05),
            names[3]: Script(),
        }
    )
    none = EvidenceSparesSettings(after_s=0.1, running=2, extra=0, keep_first=0)
    pages = await call(engine, names, spares=none).read()
    assert engine.started == names[:3]
    assert words(pages) == ["blocked", "Rendered", "Rendered", "-"]


async def test_every_result_up_to_the_last_started_carries_a_document_in_rank_order() -> None:
    """The pairing a client of 2026-11-19 relies on: `docs[i]` belongs to `results[i]` once
    copies are dropped, with documents taken from every page that has one."""
    names = urls(8)
    names[2] = names[0] + "?utm_source=feed"  # a copy the addresses show
    engine = Engine(
        {
            names[0]: Script(render_s=0.05),
            names[1]: Script(render_s=0.02, status="error"),  # replaced
            names[3]: Script(render_s=None),  # slow: a spare beside it, then given up
            names[4]: Script(render_s=0.05),
            names[5]: Script(render_s=0.05),
            names[6]: Script(render_s=0.05),
            names[7]: Script(),
        }
    )
    pages = await call(engine, names, pages=4).read()
    assert engine.started == [names[i] for i in (0, 1, 3, 4, 5, 6)]
    shown = [read.url for read in pages if read.copy_of is None]
    documents = [read.document for read in pages if read.copy_of is None and read.document]
    assert all(doc.url == shown[i] for i, doc in enumerate(documents))
    assert len(documents) == 6 and pages[7].document is None
    assert words(pages) == ["Rendered", "error", "-", "enough_sources", *["Rendered"] * 3, "-"]


class _Client:
    """The daemon side of `/v1/evidence-read` over one engine, as `daemon/evidence.py` runs it."""

    def __init__(self, engine: Engine, response: SearchResponse | None = None) -> None:
        self.engine, self.response = engine, response

    async def evidence(self, request: EvidenceRequest) -> EvidenceAnswer:
        # A daemon from before `/v1/evidence`: the client searches, then asks for the reads.
        raise ServiceError("Daemon request failed (404)", 404)

    async def search(self, request: SearchRequest) -> SearchResponse:
        assert self.response is not None
        return self.response

    async def warm(self) -> None:
        return None

    async def evidence_read(
        self, request: EvidenceReadRequest, *, enough: bool = False
    ) -> EvidenceRead:
        # Five readings end the call here whatever the client asks (test_read_set_enough.py).
        now = asyncio.get_running_loop().time()
        reads = ReadSet(
            self.engine,
            request.urls,
            pages=request.pages,
            deadline=now + request.wait_s - daemon_evidence.REPLY_S,
            prefer_until=now + 2,
            spares=QUICK,
        )
        pages = await reads.read()
        return EvidenceRead(pages=tuple(map(daemon_evidence._page, pages)), elapsed_ms=0)


def sections(reply: str) -> dict[str, str]:
    """Each source's text in a reply, by the URL on the line under its header."""
    parts = re.split(r"(?m)^\[\d+\] ", reply)[1:]
    return {part.splitlines()[1]: part for part in parts}


async def test_a_spares_reading_is_quoted_under_its_own_source_for_old_and_new_clients() -> None:
    names = urls(7)
    engine = Engine(
        {
            names[0]: Script(render_s=0.05),
            names[1]: Script(render_s=None),  # given up for the spare below
            names[2]: Script(render_s=0.05),
            names[3]: Script(render_s=0.05),
            names[4]: Script(render_s=0.05),
            names[5]: Script(render_s=0.05),  # the spare
            names[6]: Script(),
        }
    )
    question = "Which rendered page answers?"
    response = SearchResponse(
        query=question,
        results=tuple(SearchResult(title=f"Page {i}", url=url) for i, url in enumerate(names)),
    )
    request = SearchRequest(cwd=ABSOLUTE_CWD, source="mcp", query=question)
    client = _Client(engine)
    shown, documents = await evidence_client.read_results(
        client,  # type: ignore[arg-type]
        request,
        response,
        pages=5,
        wait_s=3,
    )
    assert [doc.url for doc in documents] == names[:6]
    new = render(shown, documents, question, 4000, page_limit=len(documents))
    old = render(shown, documents, question, 4000)  # a client of 2026-11-19 reads five
    assert "5 pages read" in new and "[2] docs.example.com not waited for" in new
    assert "[7] outside page limit" in new and "Rendered " + names[5] in new
    assert "4 pages read" in old and "[6]-[7] outside page limit" in old
    assert "Rendered " + names[5] not in old
    for reply in (new, old):
        for url, text in sections(reply).items():
            quoted = re.findall(r"Rendered (\S+)", text)
            assert all(found == url for found in quoted), (url, quoted)


async def test_evidence_quotes_a_reading_past_the_fifth_result() -> None:
    names = urls(7)
    scripts = {url: Script(render_s=0.05) for url in names}
    # The second result is given up for a spare: the sixth result.
    engine = Engine({**scripts, names[1]: Script(render_s=None)})
    question = "Which rendered page answers?"
    response = SearchResponse(
        query=question,
        results=tuple(SearchResult(title=f"Page {i}", url=url) for i, url in enumerate(names)),
    )
    request = SearchRequest(cwd=ABSOLUTE_CWD, source="mcp", query=question)
    reply = await evidence_client.answer(
        _Client(engine, response),  # type: ignore[arg-type]
        request,
        pages=5,
        wait_s=3,
        max_chars=4000,
    )
    assert "Rendered " + names[5] in sections(reply)[names[5]]
    assert "5 pages read" in reply and "[2] docs.example.com not waited for" in reply
