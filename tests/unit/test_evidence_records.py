"""Publisher records an `evidence` call reads beside its search (finance_records.py)."""

import asyncio
from pathlib import Path

import httpx
import pytest
from starlette.requests import Request

from hearth.answers.evidence.official import PRIMARY_MARK
from hearth.config import PolicySettings, SearchSettings, Settings
from hearth.daemon import evidence_answer
from hearth.models import Document, ScrapeOptions, SearchOptions
from hearth.policy.gate import PolicyGate
from hearth.search.client import SearxngClient
from hearth.tools.requests import EvidenceAnswer, EvidenceRequest
from tests.support.fake_engine import page
from tests.unit.test_evidence_answer import ENGINES, LISTS, ListBackend, TimedEngine, site

pytestmark = pytest.mark.slow


OWN = "https://www.sec.gov/cgi-bin/own-disp?action=getissuer&CIK="
NASDAQ = "https://www.nasdaq.com/market-activity/"


class OpenAlexEngine(TimedEngine):
    """OpenAlex's own record of a paper read as the adapter writes it; other pages at once."""

    async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
        if "title.search" in url:
            self.started[url] = asyncio.get_running_loop().time()
            text = (
                "[Attention Is All You Need](https://openalex.org/W1) · 6000 citations"
                " · same title and first author: [preprint](https://openalex.org/W2), 900"
            )
            return page(url, text=text)
        return await super().scrape(url, options)


async def ask(
    question: str,
    *,
    pages: int = 3,
    site_only: str | None = None,
    engine: TimedEngine | None = None,
) -> EvidenceAnswer:
    engine = engine or TimedEngine()
    gate = PolicyGate(Settings(policy_defaults=PolicySettings(allow_private_hosts=True)))
    backend = ListBackend(LISTS, snippet=f"Company filings on insider transactions. {question}")
    search = SearxngClient(SearchSettings(min_interval_s=0), transport=httpx.MockTransport(backend))
    body = EvidenceRequest(
        cwd=str(Path.cwd()),
        query=question,
        options=SearchOptions(engines=ENGINES, site=site_only),
        pages=pages,
        wait_s=3,
    )

    async def receive() -> dict[str, str]:
        await asyncio.Event().wait()
        return {"type": "http.disconnect"}

    try:
        return await evidence_answer.run(
            engine, gate, body, Request({"type": "http"}, receive), search
        )
    finally:
        await search.close()


def read(reply: EvidenceAnswer) -> list[str]:
    return [p.url for p in reply.pages if p.document is not None and p.document.ok]


async def test_a_finance_question_reads_the_publishers_records_first() -> None:
    reply = await ask("Insider transactions at NVDA in the last 90 days")
    first = reply.search.results[0]
    # Shown first, labelled as the publisher's own record, and read as one of the pages.
    assert first.url == OWN + "NVDA" and first.title.startswith(PRIMARY_MARK)
    assert "SEC" in first.title and "own" in first.title
    assert [p.url for p in reply.pages] == [r.url for r in reply.search.results]
    # It counts toward `pages`: two of the search's results fill the remaining places.
    assert read(reply)[0] == OWN + "NVDA" and len(read(reply)) == 3
    assert read(reply)[1:] == [site("a"), site("c")]


async def test_a_quote_question_names_each_symbols_record() -> None:
    reply = await ask("Price and market cap for COST, WMT and TGT", pages=5)
    urls = [r.url for r in reply.search.results[:3]]
    assert urls == [f"{NASDAQ}stocks/cost", f"{NASDAQ}stocks/wmt", f"{NASDAQ}stocks/tgt"]
    assert read(reply)[:3] == urls and len(read(reply)) == 5


@pytest.mark.parametrize(
    ("question", "within"),
    [("question", None), ("Insider transactions at NVDA in the last 90 days", "docs.example.com")],
)
async def test_without_records_the_call_is_the_search_alone(
    question: str, within: str | None
) -> None:
    reply = await ask(question, site_only=within)
    assert all(not r.title.startswith(PRIMARY_MARK) for r in reply.search.results)
    # The search's own distinct results in its final order, the first three read.
    assert [r.url for r in reply.search.results][:3] == [site("a"), site("c"), site("e")]
    assert read(reply) == [site("a"), site("c"), site("e")]


async def test_the_works_citing_a_paper_follow_its_own_record_as_a_second_page() -> None:
    reply = await ask(
        "Which papers cite 'Attention Is All You Need' the most?", engine=OpenAlexEngine()
    )
    paper, citing = reply.search.results[:2]
    assert "title.search" in paper.url and paper.title.startswith(PRIMARY_MARK + "OpenAlex's own")
    # The second record needs the paper's id, which only its own reading gives.
    assert "cites%3AW1%7CW2" in citing.url and "works citing it" in citing.title
    # Both are read and count toward `pages`: one search result fills the last place.
    assert read(reply) == [paper.url, citing.url, site("a")]


async def test_no_page_is_asked_for_in_a_place_that_a_record_takes() -> None:
    engine = OpenAlexEngine()
    question = "Which papers cite 'Attention Is All You Need' the most?"
    await ask(question, pages=4, engine=engine)
    # `e` is the search's third result. The paper's record and the one its reading names take
    # two of the four places, so `a` and `c` have the others.
    assert {site("a"), site("c")} <= engine.started.keys() and site("e") not in engine.started
