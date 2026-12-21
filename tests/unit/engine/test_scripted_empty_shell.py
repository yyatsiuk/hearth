"""A plain response that is an empty result its scripts may fill in never stands for the page.

A page can answer "No results found" in its markup and load the real text with a request of
its own. A browser read that gave up on that request, and a plain response, then agree on the
empty text; neither may earn a host trust, and a trusted host's scripted empty page is rendered.
"""

from datetime import UTC, datetime

import httpx
import pytest

from hearth.engine import Engine
from hearth.engine.direct.client import RawResource
from hearth.engine.http_first.checks import scripted_empty, shows_empty_result
from hearth.engine.http_first.controller import comparable
from hearth.engine.http_first.extract import read_plain
from hearth.models import Document, ScrapeOptions
from tests.support.engine_defaults import SchemeGate
from tests.unit.engine.test_http_first_router import (
    ARTICLE,
    HOST,
    ON,
    Site,
    browser_document,
    read,
    trust,
)

EMPTY = "<p>No results found</p>"
SCRIPT = '<script src="/assets/app.js"></script>'
STATIC = ARTICLE.replace("</main>", EMPTY + "</main>")
SCRIPTED = STATIC.replace("</body>", SCRIPT + "</body>")
LOADED = ARTICLE.replace(
    "</main>", "<p>Group 7013 departs from the river landing at 6 PM on Saturday.</p></main>"
)


def plain(html: str) -> tuple[RawResource, Document]:
    url, headers = HOST + "/page", {"content-type": "text/html"}
    raw = RawResource(url, url, 200, headers, html.encode(), datetime.now(UTC))
    return raw, read_plain(raw, ScrapeOptions())


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("No results found", True),
        ("No results found.", True),
        ("Nothing scheduled yet.", True),
        ("## No results found", True),
        ("**No data available**", True),
        ("- No matching items to show", True),
        ("No results found for your search in the archive", False),
        ("There were no results found by the team", False),
        ("", False),
    ],
)
def test_an_empty_result_line_is_recognized_as_the_settle_sample_recognizes_it(
    line: str, expected: bool
) -> None:
    assert shows_empty_result(f"A paragraph.\n\n{line}\n\nAnother paragraph.") is expected


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        (SCRIPTED, True),
        (STATIC, False),
        (SCRIPTED.replace(EMPTY, "<p>Nothing is scheduled.</p>"), False),
        # A script that is only data fills nothing in.
        (STATIC.replace("</body>", '<script type="application/ld+json">{}</script></body>'), False),
        (STATIC.replace("</body>", "<script>render()</script></body>"), True),
        (STATIC.replace("</body>", '<script type="module" src="/a.js"></script></body>'), True),
    ],
    ids=["scripted", "static", "not-empty", "json-ld-only", "inline", "module"],
)
def test_only_an_empty_result_beside_a_script_is_a_scripted_empty_shell(
    html: str, expected: bool
) -> None:
    raw, document = plain(html)
    assert scripted_empty(raw, document) is expected


async def test_a_trusted_host_renders_a_scripted_empty_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = Site(monkeypatch, lambda _: httpx.Response(200, html=SCRIPTED))
    site.browser_html = LOADED
    async with Engine(ON, gate=SchemeGate(), passes=None) as engine:
        await trust(engine)
        document = await read(engine, "/page")
        record = await engine.http_first.store.get(HOST)
    assert document.tier == "browser" and "departs from the river landing" in document.markdown
    assert site.renders == [HOST + "/page"]
    # The markup did not show what the browser did: the host's plain responses are not reliable.
    assert not record.trusted and record.streak == 0


async def test_a_static_empty_page_of_a_trusted_host_is_still_served_over_http(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = Site(monkeypatch, lambda _: httpx.Response(200, html=STATIC))
    async with Engine(ON, gate=SchemeGate(), passes=None) as engine:
        await trust(engine)
        document = await read(engine, "/page")
        record = await engine.http_first.store.get(HOST)
    assert document.tier == "direct" and document.meta["html_source"] == "http_first"
    assert "No results found" in document.markdown
    assert site.renders == [] and record.trusted


async def test_a_genuinely_empty_scripted_page_is_rendered_and_leaves_trust_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = Site(monkeypatch, lambda _: httpx.Response(200, html=SCRIPTED))
    site.browser_html = SCRIPTED  # the render shows the same empty result
    async with Engine(ON, gate=SchemeGate(), passes=None) as engine:
        await trust(engine)
        document = await read(engine, "/page")
        record = await engine.http_first.store.get(HOST)
    assert document.tier == "browser" and site.renders == [HOST + "/page"]
    assert "No results found" in document.markdown and record.trusted


@pytest.mark.parametrize("answer", [SCRIPTED, LOADED], ids=["same-empty-text", "loaded-page"])
async def test_readings_that_match_a_scripted_empty_shell_never_earn_trust(
    monkeypatch: pytest.MonkeyPatch, answer: str
) -> None:
    # Three browser readings that gave up on the page's data request match the markup.
    site = Site(monkeypatch, lambda _: httpx.Response(200, html=SCRIPTED))
    site.browser_html = answer
    async with Engine(ON, gate=SchemeGate(), passes=None) as engine:
        for path in ("/one", "/two", "/three", "/four"):
            assert (await read(engine, path)).tier == "browser"
        record = await engine.http_first.store.get(HOST)
    assert not record.trusted and record.streak == 0
    assert len(site.renders) == 4


async def test_a_cached_plain_empty_reading_is_read_again() -> None:
    _, empty = plain(SCRIPTED)
    _, full = plain(ARTICLE)
    async with Engine(ON, gate=SchemeGate(), passes=None) as engine:
        await trust(engine)
        assert not await engine.http_first.can_reuse(empty, ScrapeOptions())
        assert await engine.http_first.can_reuse(full, ScrapeOptions())
        # A browser reading of the same text is the read of the page itself.
        browser = browser_document(HOST + "/page", SCRIPTED)
        assert await engine.http_first.can_reuse(browser, ScrapeOptions())


def test_pending_data_prevents_comparison_even_without_empty_wording() -> None:

    doc = browser_document(HOST + "/article")
    assert comparable(doc, doc.url)
    pending = doc.model_copy(update={"meta": {**doc.meta, "pending_page_data": "true"}})
    assert not comparable(pending, doc.url)
