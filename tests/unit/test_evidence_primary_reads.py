"""A primary listing can use a requested slot even when enough aggregators are ready."""

import asyncio

import pytest

from hearth.config import EvidenceEnoughSettings, EvidenceSparesSettings
from hearth.early_reads import EarlyReadSet
from hearth.evidence import render
from hearth.evidence_official import with_primary
from hearth.models import BlockInfo, Document, SearchOptions, SearchResponse, SearchResult
from tests.support.fake_engine import page
from tests.unit.test_read_set import Engine, Script

QUESTION = "What is the first checked bag fee for Copper Finch domestic flights?"
PRIMARY = "https://copperfinch.test/bags"
BODY = "For a domestic flight, the first checked bag starts at $45."


class BagPages(Engine):
    def __init__(self, addresses: tuple[str, ...], *, blocked: bool) -> None:
        super().__init__({u: Script(render_s=0.08 if u == PRIMARY else 0.001) for u in addresses})
        self.blocked = blocked

    async def _render(self, url: str, script: Script) -> Document:
        doc = await super()._render(url, script)
        if url == PRIMARY and self.blocked:
            return doc.model_copy(
                update={
                    "status": "blocked",
                    "block": BlockInfo(kind="challenge", evidence="check", suggestion="Read later"),
                }
            )
        if url == PRIMARY:
            return doc.model_copy(
                update={
                    "markdown": "# Baggage\n\nFor a domestic flight, the first checked bag is $50."
                }
            )
        preface = "# Copper Finch domestic flights\n\nThe first checked bag fee is explained below."
        return doc.model_copy(update={"markdown": f"{preface}\n\n{BODY}"})


@pytest.mark.parametrize(("blocked", "slots"), [(False, 4), (False, 5), (True, 4)])
async def test_primary_at_rank_five_gets_a_slot_and_its_read_is_awaited(
    blocked: bool, slots: int
) -> None:
    aggregators = tuple(f"https://source{i}.test/bags" for i in range(1, 10))
    urls = (*aggregators[:4], PRIMARY, *aggregators[4:])
    results = tuple(SearchResult(url=url, title="Checked bag fees") for url in urls)
    engine = BagPages(urls, blocked=blocked)
    loop = asyncio.get_running_loop()
    reads = EarlyReadSet(
        engine,
        pages=slots,
        until=loop.time() + 1,
        prefer_s=0.2,
        most=slots,
        spares=EvidenceSparesSettings(extra=0, after_s=0, pending_after_s=0),
        enough=EvidenceEnoughSettings(),
    )
    reads.order(urls, deadline=loop.time() + 1, reply_after_s=0.01, question=QUESTION)
    pages = await reads.read()
    assert engine.started == [PRIMARY, *aggregators[: slots - 1]]
    assert tuple(page.url for page in pages) == urls
    assert pages[4].document is not None and pages[4].document.status == (
        "blocked" if blocked else "ok"
    )
    docs = tuple(page.document for page in pages if page.document is not None)
    text = render(SearchResponse(query=QUESTION, results=results), docs, QUESTION, 1300)
    assert len(text) <= 1300
    assert "The first checked bag fee is explained below." not in text
    if blocked:
        assert BODY in text
        line = text.split(BODY, 1)[1].splitlines()[1]
        assert "Primary page unread (blocked" in line and PRIMARY in line
    else:
        assert "the first checked bag is $50." in text
        assert text.split("---\n", 1)[1].startswith("[5]")


async def test_search_mark_protects_a_result_on_a_third_party_domain() -> None:
    aggregators = tuple(f"https://source{i}.test/fee" for i in range(1, 10))
    record = SearchResult(url="https://registry.test/tariff", title="Filed tariff")
    addresses = (*aggregators, record.url)
    engine = Engine({u: Script(render_s=0.08 if u == record.url else 0.001) for u in addresses})
    loop = asyncio.get_running_loop()
    reads = EarlyReadSet(
        engine,
        pages=4,
        until=loop.time() + 1,
        prefer_s=0.2,
        most=4,
        spares=EvidenceSparesSettings(extra=0, after_s=0, pending_after_s=0),
        enough=EvidenceEnoughSettings(),
    )
    search = SearchResponse(
        query=QUESTION, results=tuple(SearchResult(url=u, title="Summary") for u in aggregators)
    )

    async def search_with_record() -> SearchResponse:
        return with_primary(search, SearchOptions(), record, slot=4)

    response = await asyncio.create_task(search_with_record())
    urls = tuple(result.url for result in response.results)
    reads.order(urls, deadline=loop.time() + 1, reply_after_s=0.01, question=QUESTION)
    pages = await reads.read()
    assert engine.started == [record.url, *aggregators[:3]]
    assert pages[4].document and pages[4].document.ok


def test_rate_passage_needs_a_value_in_the_rate_column() -> None:
    question = "What is the Copper Finch policy interest rate?"
    results = (
        SearchResult(url="https://copperfinch.test/rates", title="Policy interest rate"),
        SearchResult(url="https://summary.test/rates", title="Policy interest rate summary"),
    )
    bare = "| Year | Policy interest rate |\n| --- | --- |\n| 2026 | pending |"
    row = "| Date | Target (%) |\n| --- | --- |\n| August 6, 2025 | 2.25 |"
    text = render(
        SearchResponse(query=question, results=results),
        (page(results[0].url, text=row), page(results[1].url, text=bare)),
        question,
        1100,
    )
    assert row in text and "pending" not in text
