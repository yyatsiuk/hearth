"""An arXiv paper's record, text and citations are asked for together, the record in one call."""

import asyncio
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from hearth.config import Settings
from hearth.engine.adapters.cooldown import EndpointCooldown
from hearth.engine.adapters.errors import AdapterEndpointError
from hearth.engine.adapters.fetch import FetchContext, fetch
from hearth.engine.direct.client import DirectClient
from hearth.models import Document, ScrapeOptions
from hearth.reading.request_budget import RequestBudget
from tests.support.engine_defaults import SchemeGate
from tests.unit.engine.test_pr_adapters_fetch import no_browser

_HTML = "<html><body><article><h2>1 Introduction</h2><p>The full text.</p></article></body></html>"


def _feed(*versions: int) -> str:
    entries = "".join(
        f"<entry><id>http://arxiv.org/abs/2401.01234v{v}</id><title>Sample</title>"
        f"<published>2024-01-01T00:00:00Z</published><updated>2024-01-0{v}T00:00:00Z</updated>"
        f"<author><name>Writer of v{v}</name></author><summary>Abstract of v{v}.</summary></entry>"
        for v in versions
    )
    return f'<feed xmlns="http://www.w3.org/2005/Atom">{entries}</feed>'


class Site:
    """arXiv and OpenAlex: what was asked, and how many requests were open at once."""

    def __init__(self, record: str, *, record_status: int = 200, html_status: int = 200) -> None:
        self.record, self.record_status, self.html_status = record, record_status, html_status
        self.asked: list[str] = []
        self.open = self.most = 0
        self.wait: Callable[[str], float] = lambda host: 0.02

    async def answer(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.asked.append(url)
        self.open += 1
        self.most = max(self.most, self.open)
        try:
            await asyncio.sleep(self.wait(request.url.host))
        finally:
            self.open -= 1
        if request.url.host == "export.arxiv.org":
            return httpx.Response(self.record_status, text=self.record)
        if request.url.host == "api.openalex.org":
            cites = "cites" in url
            work = '{"results": []}' if cites else '{"id": "https://openalex.org/W1"}'
            return httpx.Response(200, text=work)
        if "/html/" in url:
            return httpx.Response(self.html_status, text=_HTML)
        return httpx.Response(200, content=b"%PDF-", headers={"content-type": "application/pdf"})

    def hosts(self) -> list[str]:
        return sorted(urlsplit(url).netloc for url in self.asked)


@asynccontextmanager
async def _context(
    site: Site, url: str, cooldown: EndpointCooldown | None = None
) -> AsyncIterator[FetchContext]:
    gate = SchemeGate()
    async with DirectClient(gate, transport=httpx.MockTransport(site.answer)) as direct:
        yield FetchContext(
            url, direct, gate, no_browser, Settings(), time.monotonic() + 8, cooldown
        )


async def _read(site: Site, url: str) -> Document:
    async with _context(site, url) as ctx:
        capture = await fetch(ctx, ScrapeOptions())
    assert capture is not None
    return capture.parse(ScrapeOptions())


@pytest.mark.parametrize(
    ("versions", "shown"), [((3, 1), "Version: v1 of 3"), ((1, 3), "of 3"), ((1,), "v1 of 1")]
)
async def test_one_record_call_gives_the_pinned_version_and_the_newest(
    versions: tuple[int, ...], shown: str
) -> None:
    # The API returns both, newest first, and one entry when the pinned version is the newest.
    site = Site(_feed(*versions))
    doc = await _read(site, "https://arxiv.org/abs/2401.01234v1")
    assert shown in doc.markdown and "The full text." in doc.markdown
    assert "Writer of v1" in doc.markdown and "Abstract of v1." in doc.markdown
    assert "Writer of v3" not in doc.markdown
    records = [url for url in site.asked if "export.arxiv.org" in url]
    assert [parse_qs(urlsplit(u).query)["id_list"] for u in records] == [
        ["2401.01234v1,2401.01234"]
    ]


async def test_a_version_that_does_not_exist_is_never_answered_with_another() -> None:
    # arXiv then returns the newest version alone.
    with pytest.raises(ValueError, match="different paper version"):
        await _read(Site(_feed(3)), "https://arxiv.org/abs/2401.01234v9")


async def test_record_text_and_citations_are_asked_side_by_side() -> None:
    site = Site(_feed(1))
    await _read(site, "https://arxiv.org/abs/2401.01234")
    assert site.most == 3
    assert site.hosts() == ["api.openalex.org"] * 2 + ["arxiv.org", "export.arxiv.org"]


async def test_a_refused_record_ends_the_other_requests() -> None:
    site = Site("", record_status=503)
    site.wait = lambda host: 0.02 if host == "export.arxiv.org" else 5
    async with _context(site, "https://arxiv.org/abs/2401.01234") as ctx:
        started = time.monotonic()
        with pytest.raises(AdapterEndpointError) as refused:
            await fetch(ctx, ScrapeOptions())
    assert refused.value.resource.status == 503
    assert time.monotonic() - started < 2 and site.open == 0


async def test_a_record_service_that_is_cooling_down_starts_no_other_request() -> None:
    cooldown = EndpointCooldown()
    cooldown.exhausted("export.arxiv.org", ValueError("out of quota"))
    site = Site(_feed(1))
    async with _context(site, "https://arxiv.org/abs/2401.01234", cooldown) as ctx:
        with pytest.raises(ValueError, match="out of quota"):
            await fetch(ctx, ScrapeOptions())
    assert site.asked == []


async def test_a_read_out_of_time_blames_only_the_service_it_waited_for() -> None:
    # Three such reads in a row would switch off arxiv.org for every link to a paper.
    cooldown = EndpointCooldown()
    site = Site(_feed(1))
    site.wait = lambda host: 0.02 if host == "api.openalex.org" else 5
    async with _context(site, "https://arxiv.org/abs/2401.01234", cooldown) as ctx:
        with pytest.raises(TimeoutError):
            async with RequestBudget(1, exclude_queue=False):
                await fetch(ctx, ScrapeOptions())
    assert {"export.arxiv.org", "arxiv.org"} <= set(site.hosts()) and site.open == 0
    assert cooldown._timeouts == {"export.arxiv.org": 1}


async def test_a_paper_without_html_still_reads_its_pdf() -> None:
    site = Site(_feed(1), html_status=404)
    async with _context(site, "https://arxiv.org/abs/2401.01234") as ctx:
        capture = await fetch(ctx, ScrapeOptions())
    assert capture is not None
    assert any(r.url == "https://arxiv.org/pdf/2401.01234" for r in capture.resources)
