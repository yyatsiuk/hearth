"""A plain read applies the page's own linked style sheets, as the browser's computed style does.

On one large encyclopedia the plain reading kept hidden categories, a "retrieved from" footer and
coordinate downloads that the page's linked style sheets hide, so its agreement with the
browser fell below 0.95 and the host never earned plain HTTP (docs/DESIGN.md section 5, HTTP first).
"""

import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime

import httpx
import pytest

from hearth.engine import Engine
from hearth.engine.direct.client import RawResource
from hearth.engine.http_first import sheets as sheets_module
from hearth.engine.http_first.cell_variants import CellStyles
from hearth.engine.http_first.extract import read_plain, stylesheet_links
from hearth.engine.http_first.sheets import SHEET_BYTES, LinkedSheets
from hearth.models import ScrapeOptions
from tests.support.engine_defaults import SchemeGate
from tests.unit.engine.test_http_first_router import HOST, ON, Site, read, trust

PAGE_URL = HOST + "/wiki/Failover"
PROSE = "".join(
    f"<p>Step {i}. The operator drains the queue, checks the replica lag and only then "
    "promotes the standby, writing each decision into the change log.</p>"
    for i in range(8)
)
FURNITURE = (
    "<div class='catlinks-hidden'>"
    + "".join(
        f"<p>Hidden categories {i}: pages using a deprecated template, retrieved from a log.</p>"
        for i in range(6)
    )
    + "</div>"
)
SHEET = ".catlinks-hidden{display:none}@media print{.print-only{display:none}}"


def page(head: str = "", body: str = FURNITURE) -> str:
    return (
        f"<!doctype html><html><head><title>Failover</title>{head}</head><body><main>"
        f"<h1>Failover guide</h1>{PROSE}{body}</main></body></html>"
    )


def raw_of(html: str, url: str = PAGE_URL) -> RawResource:
    return RawResource(
        url, url, 200, {"content-type": "text/html"}, html.encode(), datetime.now(UTC)
    )


# What the page links


@pytest.mark.parametrize(
    ("head", "expected"),
    [
        ("<link rel='stylesheet' href='/a.css'>", [HOST + "/a.css"]),
        ("<link href='b.css' rel='stylesheet'>", [HOST + "/wiki/b.css"]),
        ("<link rel='stylesheet' href='//docs.example-forum.com/c.css'>", [HOST + "/c.css"]),
        ("<link rel='stylesheet' href='/a.css?x=1&amp;y=2'>", [HOST + "/a.css?x=1&y=2"]),
        ("<link rel='stylesheet' media='screen' href='/a.css'>", [HOST + "/a.css"]),
        ("<link rel='stylesheet' media='all' href='/a.css'>", [HOST + "/a.css"]),
        ("<link rel='stylesheet' media='print' href='/a.css'>", []),
        ("<link rel='stylesheet' media='print, screen' href='/a.css'>", [HOST + "/a.css"]),
        ("<link rel='stylesheet' href='https://cdn.example.org/a.css'>", []),
        ("<link rel='stylesheet' href='https://docs.example-forum.com:8443/a.css'>", []),
        ("<link rel='preload' as='style' href='/a.css'>", []),
        ("<link rel='alternate stylesheet' href='/a.css'>", []),
        ("<link rel='icon' href='/a.ico'>", []),
        ("<link rel='stylesheet'>", []),
        ("<!-- <link rel='stylesheet' href='/a.css'> -->", []),
        ("<link rel='stylesheet' href='javascript:alert(1)'>", []),
    ],
)
def test_only_same_host_screen_style_sheets_in_the_head_are_linked(
    head: str, expected: list[str]
) -> None:
    assert stylesheet_links(raw_of(page(head))) == tuple(expected)


def test_at_most_four_sheets_in_the_order_the_page_lists_them() -> None:
    head = "".join(f"<link rel='stylesheet' href='/s{i}.css'>" for i in range(6))
    assert stylesheet_links(raw_of(page(head))) == tuple(HOST + f"/s{i}.css" for i in range(4))


def test_a_page_that_opens_with_an_xml_declaration_links_its_sheets_too() -> None:
    # Company filings are XHTML; the parser refuses text that still declares its encoding.
    html = "<?xml version='1.0' encoding='ASCII'?>\n" + page(
        "<link rel='stylesheet' href='/a.css'>"
    )
    assert stylesheet_links(raw_of(html)) == (HOST + "/a.css",)


def test_a_link_in_the_body_is_not_a_head_style_sheet() -> None:
    html = page(body="<link rel='stylesheet' href='/late.css'>")
    assert stylesheet_links(raw_of(html)) == ()


# What the reader does with them


def test_a_linked_sheet_hides_a_block_that_the_markup_alone_shows() -> None:
    raw = raw_of(page("<link rel='stylesheet' href='/site.css'>"))
    assert "Hidden categories" in read_plain(raw, ScrapeOptions()).markdown
    text = read_plain(raw, ScrapeOptions(), (SHEET,)).markdown
    assert "Hidden categories" not in text
    assert "promotes the standby" in text


def test_an_inline_style_hides_a_block_outside_a_cell_too() -> None:
    raw = raw_of(page(f"<style>{SHEET}</style>"))
    assert "Hidden categories" not in read_plain(raw, ScrapeOptions()).markdown


def test_an_inline_display_still_wins_over_a_sheet() -> None:
    body = "<div class='catlinks-hidden' style='display:block'><p>Shown by its own style</p></div>"
    text = read_plain(raw_of(page(body=body)), ScrapeOptions(), (SHEET,)).markdown
    assert "Shown by its own style" in text


@pytest.mark.parametrize(
    ("media", "hidden"),
    [
        ("screen", True),
        ("all", True),
        ("only screen", True),
        ("screen and (min-width: 600px)", True),
        ("print", False),
        ("speech", False),
        ("screen and (max-width: 600px)", False),
    ],
)
def test_a_bare_screen_or_all_media_query_is_true_and_print_is_not(
    media: str, hidden: bool
) -> None:
    sheet = CellStyles(1280.0, [f"@media {media}{{.x{{display:none}}}}"])
    assert sheet.hidden("x") is hidden


# What the controller fetches


def css(text: str = SHEET) -> httpx.Response:
    return httpx.Response(200, headers={"content-type": "text/css"}, text=text)


def serving(
    sheet: httpx.Response | None = None, head: str = "<link rel='stylesheet' href='/site.css'>"
) -> Callable[[httpx.Request], httpx.Response]:
    def serve(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(".css"):
            return sheet if sheet is not None else css()
        return httpx.Response(200, html=page(head))

    return serve


async def compared(engine: Engine, *paths: str) -> None:
    """Browser reads of `paths`, each followed by its background comparison, finished."""
    for path in paths:
        await read(engine, path)
    await engine.http_first.drain()


async def test_a_trusted_read_applies_a_sheet_a_comparison_fetched_and_asks_for_nothing_more(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = Site(monkeypatch, serving())  # Site checks the user agent and the absence of cookies
    site.browser_html = page(body="")
    async with Engine(ON, gate=SchemeGate(), passes=None) as engine:
        await compared(engine, "/one")
        await trust(engine)
        site.requests.clear()
        document = await read(engine, "/four")
    assert document.tier == "direct" and document.meta["html_source"] == "http_first"
    assert "Hidden categories" not in document.markdown
    assert "promotes the standby" in document.markdown
    assert site.requests == [HOST + "/four"]


async def test_a_read_someone_waits_for_never_waits_for_a_sheet_it_has_not_seen(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Sheets share the host's pacing with its pages: fetched on a waited-for read, each one
    # held the page behind it (about a second a read in a replay of real calls).
    site = Site(monkeypatch, serving())
    async with Engine(ON, gate=SchemeGate(), passes=None) as engine:
        await trust(engine)
        document = await read(engine, "/four")
    assert document.tier == "direct"
    assert "Hidden categories" in document.markdown  # as before sheets were read at all
    assert site.requests == [HOST + "/four"]


async def test_a_sheet_is_fetched_once_for_every_page_of_the_daemon(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = Site(monkeypatch, serving())
    site.browser_html = page(body="")
    async with Engine(ON, gate=SchemeGate(), passes=None) as engine:
        await compared(engine, "/a", "/b", "/c")
    assert [url for url in site.requests if url.endswith(".css")] == [HOST + "/site.css"]


async def test_a_sheet_that_fails_leaves_its_rules_out_and_the_page_is_still_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = Site(monkeypatch, serving(httpx.Response(404, text="gone")))
    async with Engine(ON, gate=SchemeGate(), passes=None) as engine:
        await compared(engine, "/one")
        await trust(engine)
        document = await read(engine, "/four")
    assert document.tier == "direct"
    assert "Hidden categories" in document.markdown
    assert [url for url in site.requests if url.endswith(".css")] == [HOST + "/site.css"]


async def test_a_sheet_from_another_host_is_never_requested(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    head = "<link rel='stylesheet' href='https://cdn.example.org/site.css'>"
    site = Site(monkeypatch, serving(head=head))
    async with Engine(ON, gate=SchemeGate(), passes=None) as engine:
        await compared(engine, "/one")
    assert site.requests == [HOST + "/one"]


async def test_the_background_comparison_asks_for_the_sheet_and_agrees_with_the_browser(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = Site(monkeypatch, serving())
    site.browser_html = page(body="")  # Chrome does not show what the sheet hides
    async with Engine(ON, gate=SchemeGate(), passes=None) as engine:
        document = await read(engine, "/one")
        record = await engine.http_first.store.get(HOST)
    assert document.tier == "browser"
    assert site.requests == [HOST + "/one", HOST + "/site.css"]
    assert record.streak == 1


# The fetch itself: one request each, short, small and only while there is time


class Client:
    """Stands in for the plain client: records every request."""

    def __init__(self, reply: httpx.Response | Exception | None = None) -> None:
        self.calls: list[tuple[str, float, int | None, Mapping[str, str]]] = []
        self.reply = reply if reply is not None else css()

    async def fetch(
        self,
        url: str,
        *,
        timeout: float,  # noqa: ASYNC109 - mirrors the client's signature
        max_bytes: int | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> RawResource:
        self.calls.append((url, timeout, max_bytes, headers or {}))
        if isinstance(self.reply, Exception):
            raise self.reply
        return RawResource(
            url,
            url,
            self.reply.status_code,
            dict(self.reply.headers),
            self.reply.content,
            datetime.now(UTC),
        )


LINKED = raw_of(page("<link rel='stylesheet' href='/site.css'>"))


async def test_each_sheet_gets_at_most_two_seconds_and_one_megabyte() -> None:
    client = Client()
    texts = await LinkedSheets().read(client, LINKED, time.monotonic() + 60)
    assert texts == (SHEET,)
    [(url, seconds, limit, headers)] = client.calls
    assert url == HOST + "/site.css"
    assert seconds == 2.0 and limit == SHEET_BYTES == 1024 * 1024
    assert headers["Accept"].startswith("text/css")


async def test_no_sheet_is_requested_when_the_deadline_leaves_no_time() -> None:
    client = Client()
    # A quarter of the time left would be under half a second.
    assert await LinkedSheets().read(client, LINKED, time.monotonic() + 1.5) == ()
    assert client.calls == []
    # A sheet not asked for for lack of time is asked for by a read with time.
    assert await LinkedSheets().read(client, LINKED, time.monotonic() + 60) == (SHEET,)


async def test_the_time_for_a_sheet_is_a_quarter_of_what_is_left() -> None:
    client = Client()
    await LinkedSheets().read(client, LINKED, time.monotonic() + 4.0)
    assert 0.9 < client.calls[0][1] <= 1.0


@pytest.mark.parametrize(
    "reply",
    [
        httpx.Response(404, headers={"content-type": "text/css"}, text="x"),
        httpx.Response(200, headers={"content-type": "text/html"}, text="<html>"),
        TimeoutError("slow"),
        httpx.ReadTimeout("slow"),
    ],
    ids=["404", "not-css", "timeout", "read-timeout"],
)
async def test_a_sheet_that_fails_gives_no_rules_and_is_not_asked_again_for_a_while(
    monkeypatch: pytest.MonkeyPatch, reply: httpx.Response | Exception
) -> None:
    clock = [1000.0]
    monkeypatch.setattr(sheets_module.time, "monotonic", lambda: clock[0])
    client, cache = Client(reply), LinkedSheets()
    deadline = clock[0] + 60
    assert await cache.read(client, LINKED, deadline) == ()
    assert await cache.read(client, LINKED, deadline) == ()
    assert len(client.calls) == 1
    clock[0] += 301
    assert await cache.read(client, LINKED, clock[0] + 60) == ()
    assert len(client.calls) == 2


async def test_the_sheets_remembered_are_bounded_and_the_least_recently_used_goes_first() -> None:
    client, cache = Client(), LinkedSheets(size=2)
    pages = [raw_of(page(f"<link rel='stylesheet' href='/s{i}.css'>")) for i in (1, 2, 3)]
    for linked in (*pages, pages[1], pages[0]):
        await cache.read(client, linked, time.monotonic() + 60)
    # s1 and s2 filled it, s3 pushed s1 out, s2 was a hit, and s1 had to be fetched again.
    assert [url.rsplit("/", 1)[1] for url, *_ in client.calls] == [
        "s1.css",
        "s2.css",
        "s3.css",
        "s1.css",
    ]


# What a single class's rule may not hide


@pytest.mark.parametrize(
    ("sheet", "classes"),
    [
        # An accordion's open panel: the state class shows what the single class hides.
        (".collapse{display:none}.collapse.in{display:block}", "panel collapse in"),
        # A page's script marks the root, and a descendant rule shows the block.
        (".js-only{display:none}.js .js-only{display:block}", "js-only"),
        (".tab{display:none}.tabs > .tab:first-child{display:flex}", "tab"),
    ],
)
def test_a_class_another_rule_can_show_is_not_hidden(sheet: str, classes: str) -> None:
    body = f"<div class='{classes}'><p>The open panel says the standby is promoted last.</p></div>"
    text = read_plain(raw_of(page(body=body)), ScrapeOptions(), (sheet,)).markdown
    assert "standby is promoted last" in text


def test_a_rule_that_only_hides_again_does_not_keep_a_class_shown() -> None:
    sheet = ".catlinks-hidden{display:none}.wide .catlinks-hidden{display:none}"
    text = read_plain(raw_of(page()), ScrapeOptions(), (sheet,)).markdown
    assert "Hidden categories" not in text


def test_large_linked_sheets_leave_room_for_the_pages_own_styles() -> None:
    filler = ".x{color:red}" * 200_000  # 2.8 million characters of rules that hide nothing
    raw = raw_of(page(f"<style>{SHEET}</style>"))
    text = read_plain(raw, ScrapeOptions(), (filler,)).markdown
    assert "Hidden categories" not in text
    assert "promotes the standby" in text
