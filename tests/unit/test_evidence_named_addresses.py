"""Addresses the caller names are each read; one left out is named (docs/DESIGN.md section 10)."""

import asyncio

import pytest

from hearth.answers.evidence import client as evidence_client
from hearth.answers.evidence.named import named_reply
from hearth.answers.evidence.read_set import ReadSet
from hearth.daemon import evidence as daemon_evidence
from hearth.models import Document, ScrapeOptions, SearchResponse, SearchResult
from hearth.search.result_copies import LeftOut
from hearth.tools.requests import EvidenceRead, EvidenceReadRequest, SearchRequest
from tests.support.fake_engine import page
from tests.support.platform import ABSOLUTE_CWD

SITE = "https://trips.example.com/"
QUESTION = "What do the fares cost?"


class _Pages:
    """The daemon side of `/v1/evidence-read` over pages that say what they are."""

    def __init__(self, texts: dict[str, str], lands: dict[str, str] | None = None) -> None:
        self.texts, self.lands = texts, lands or {}
        self.visited: list[str] = []

    async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
        self.visited.append(url)
        return page(url, text=self.texts[url]).model_copy(
            update={"final_url": self.lands.get(url, url)}
        )

    async def close(self) -> None:
        return None

    async def evidence_read(
        self, request: EvidenceReadRequest, *, enough: bool = False
    ) -> EvidenceRead:
        now = asyncio.get_running_loop().time()
        reads = ReadSet(
            self,
            request.urls,
            pages=request.pages,
            deadline=now + request.wait_s - daemon_evidence.REPLY_S,
            prefer_until=now + 3,
            named=request.named,
        )
        pages = await reads.read()
        return EvidenceRead(pages=tuple(map(daemon_evidence._page, pages)), elapsed_ms=0)


async def _ask(pages: _Pages, urls: list[str]) -> str:
    request = SearchRequest(cwd=ABSOLUTE_CWD, source="mcp", query=QUESTION)
    reply = await evidence_client.answer_pages(
        pages,  # type: ignore[arg-type]
        request,
        tuple(urls),
        wait_s=3,
        max_chars=4000,
    )
    return reply.text


@pytest.mark.parametrize(
    ("first", "second"),
    [
        # A server reads the values of a repeated parameter in the order sent.
        (SITE + "trip?stop=Reno&stop=Boise", SITE + "trip?stop=Boise&stop=Reno"),
        # A file and a second file whose name ends `.md`.
        (SITE + "fare.txt", SITE + "fare.txt.md"),
        (SITE + "trip/", SITE + "trip"),
        (SITE + "fare?lang=en#/north", SITE + "fare?lang=en#/south"),
    ],
)
async def test_named_addresses_that_differ_in_what_a_server_reads_are_each_read(
    first: str, second: str
) -> None:
    pages = _Pages({first: "Costs 45 credits.", second: "Costs 93 credits."})
    text = await _ask(pages, [first, second])
    assert sorted(pages.visited) == sorted([first, second])
    assert "2 results · 2 pages read" in text and "copies left out" not in text
    # Each figure stands under its own address.
    head = [text.index(f"\n{url}\n") for url in (first, second)]
    assert head[0] < text.index("45 credits") < head[1] < text.index("93 credits")


async def test_a_named_address_that_repeats_an_earlier_request_is_named_in_the_reply() -> None:
    page_url = SITE + "fare.txt"
    tracked = page_url + "?utm_source=feed"
    pages = _Pages({page_url: "Costs 45 credits."})
    text = await _ask(pages, [page_url, tracked, page_url])
    assert pages.visited == [page_url]
    assert "1 results · 1 page read" in text
    assert f"copies left out: {tracked} (of [1]), {page_url} (of [1])" in text


async def test_a_named_address_that_redirects_to_another_named_one_is_named_in_the_reply() -> None:
    old, new = SITE + "old", SITE + "new"
    pages = _Pages({old: "Costs 45 credits.", new: "Costs 45 credits."}, {old: new})
    text = await _ask(pages, [old, new])
    assert text.count("Costs 45 credits.") == 1 and "1 results · 1 page read" in text
    assert "copies left out:" in text and new in text.partition("copies left out:")[2]


async def test_a_search_listing_names_the_results_it_leaves_out_as_copies() -> None:
    twin = SITE + "guide.md"
    shown, documents, left_out = await _listing(SITE + "guide", twin)
    assert [r.url for r in shown.results] == [SITE + "guide"] and len(documents) == 1
    assert [(c.url, c.of) for c in left_out] == [(twin, SITE + "guide")]


async def _listing(*urls: str) -> evidence_client._Shown:
    pages = _Pages(dict.fromkeys(urls, "Costs 45 credits."))
    request = SearchRequest(cwd=ABSOLUTE_CWD, source="mcp", query=QUESTION)
    response = SearchResponse(
        query=QUESTION, results=tuple(SearchResult(title=u, url=u) for u in urls)
    )
    return await evidence_client._read_results(
        pages,  # type: ignore[arg-type]
        request,
        response,
        pages=2,
        wait_s=3,
        enough=False,
    )


@pytest.mark.parametrize("budget", [1000, 1300, 4000])
@pytest.mark.parametrize("text", ["Key " + "relay " * 400, ""])
def test_the_copies_note_names_three_addresses_and_stays_inside_the_reply_limit(
    budget: int, text: str
) -> None:
    url = SITE + "fare.txt"
    response = SearchResponse(query=QUESTION, results=(SearchResult(title="Fares", url=url),))
    left = tuple(LeftOut(f"{url}?{'q' * 150}{i}", url) for i in range(5))
    reply = named_reply(response, [page(url, text=text)], budget, source="cli", left_out=left)
    assert len(reply.text) <= budget
    assert "copies left out: " in reply.text and "+2 more" in reply.text
    assert reply.text.count("(of [1])") == 3 and "q" * 100 not in reply.text.replace("…", "")
