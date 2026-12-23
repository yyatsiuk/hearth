"""`search` answers with passages of the pages it found, then every other result."""

import logging
import re
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult

import hearth.daemon.app as daemon
from hearth.config import PolicySettings, SearchSettings, Settings
from hearth.daemon import client
from hearth.mcp import server as mcp_server
from hearth.models import Document, ScrapeOptions
from hearth.search.client import SearxngClient
from hearth.tools.reply import ReplyCall
from hearth.tools.requests import Health
from tests.support.fake_engine import page
from tests.support.platform import ABSOLUTE_CWD

SITE = "https://garden.example.com"
QUERY = "copper kettle capacity"
FACT = "The copper kettle capacity is nine litres."
_HEADER = re.compile(r"^\[(\d+)\] .*\n(https://\S+)$", re.M)


class Reader:
    """Pages by address; any other address fails. Keeps the options of every read."""

    def __init__(self) -> None:
        self.pages: dict[str, str] = {}
        self.reads: list[tuple[str, ScrapeOptions]] = []

    async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
        self.reads.append((url, options or ScrapeOptions()))
        text = self.pages.get(url)
        if text is None:
            return page(url, text="").model_copy(update={"status": "not_found"})
        return page(url, text=text)

    async def close(self) -> None:
        return None


class Backend:
    """A SearXNG fake with one engine per category: its listing, or an outage."""

    def __init__(self) -> None:
        self.rows: list[tuple[str, str]] = []
        self.down = False
        self.asked: list[tuple[str, str]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/config":
            engines = [
                {"name": "plain", "enabled": True, "categories": ["general"]},
                {"name": "daily", "enabled": True, "categories": ["news"]},
            ]
            return httpx.Response(200, json={"engines": engines})
        if self.down:
            return httpx.Response(500)
        self.asked.append((request.url.params["engines"], request.url.params["q"]))
        rows = [{"url": url, "title": "Kettle notes", "content": text} for url, text in self.rows]
        return httpx.Response(200, json={"results": rows})


class Door:
    def __init__(self, reader: Reader, backend: Backend, http: httpx.AsyncClient) -> None:
        self.reader, self.backend, self.http = reader, backend, http

    def list(self, *paths: str, read: int = 5, snippet: str = QUERY) -> list[str]:
        """List these addresses; the first `read` have a page that states the fact."""
        urls = [SITE + path for path in paths]
        self.backend.rows = [(url, f"{snippet} at place {i}") for i, url in enumerate(urls, 1)]
        self.reader.pages = {url: f"{FACT} Noted at {url} today." for url in urls[:read]}
        return urls

    async def call(self, name: str = "search", **arguments: Any) -> CallToolResult:
        given = arguments if name == "batch_search" else {"query": QUERY, **arguments}
        reply = await mcp_server.server.call_tool(name, given)
        assert isinstance(reply, CallToolResult)
        return reply

    async def text(self, name: str = "search", **arguments: Any) -> str:
        reply = await self.call(name, **arguments)
        assert not reply.is_error
        return "\n".join(item.text for item in reply.content if item.type == "text")

    async def command_line(self, *, json_output: bool) -> str:
        body = ReplyCall(
            cwd=ABSOLUTE_CWD, arguments={"query": QUERY}, source="cli", json_output=json_output
        )
        reply = await self.http.post("/v1/reply/tools/search", json=body.model_dump(mode="json"))
        return str(reply.json()["text"])


@pytest.fixture
async def door(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Door]:
    reader, backend = Reader(), Backend()
    settings = Settings(policy_defaults=PolicySettings(allow_private_hosts=True))
    monkeypatch.setattr(daemon, "create_engine", lambda *a, **kw: reader)
    monkeypatch.setattr(daemon, "configure_logging", lambda *a: logging.getLogger("kettle"))
    monkeypatch.setattr(
        daemon,
        "SearxngClient",
        lambda _, *, engine, **kw: SearxngClient(
            SearchSettings(min_interval_s=0),
            engine=engine,
            cache=kw["cache"],
            transport=httpx.MockTransport(backend),
        ),
    )
    app = daemon.create_app(settings, lambda: None)

    def http() -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://fixture")

    async def ready() -> Health:
        return Health(version="test", build_id="fixture", pid=1, policy_hash=settings.policy_hash)

    monkeypatch.setattr(client, "ensure_running", ready)
    monkeypatch.setattr(
        client.ServiceClient, "__init__", lambda self: setattr(self, "_http", http())
    )
    async with app.router.lifespan_context(app), http() as direct:
        yield Door(reader, backend, direct)


def numbered(text: str) -> dict[int, str]:
    return {int(number): url for number, url in _HEADER.findall(text)}


async def test_the_reply_holds_passages_and_names_every_result_once(door: Door) -> None:
    urls = door.list(*(f"/n{i}" for i in range(1, 21)), snippet=f"{QUERY} by season " * 24)
    text = await door.text(max_results=20)

    assert text.count("(untrusted; token=") == 1  # one list, not passages and a second listing
    assert f"{FACT} Noted at {urls[0]} today." in text
    assert numbered(text) == dict(enumerate(urls, 1))
    assert "sources omitted" not in text  # none is


async def test_a_parent_address_stays_when_a_longer_one_is_shown(door: Door) -> None:
    urls = door.list("/guide/part-two", "/guide", "/", read=1, snippet="An unrelated catalogue")
    assert list(numbered(await door.text()).values()) == urls


async def test_the_unread_numbers_are_the_numbers_of_the_list(door: Door) -> None:
    urls = door.list(*(f"/n{i}" for i in range(1, 9)), read=2, snippet="An unrelated catalogue")
    text = await door.text()

    unread = re.search(r"unread: (.+)", text)
    assert unread
    named = {int(n) for n in re.findall(r"\[(\d+)\]", unread[1])}
    assert named and all(numbered(text)[n] == urls[n - 1] for n in named)


async def test_a_search_no_engine_answered_is_an_error(door: Door) -> None:
    door.backend.down = True
    with pytest.raises(ToolError, match=r"^Status: ERROR"):
        await door.call()


async def test_an_empty_search_says_zero_results_and_is_no_error(door: Door) -> None:
    text = await door.text()
    assert "Zero results." in text and "evidence" not in text


@pytest.mark.parametrize(("size", "told"), [(None, False), (3000, True)])
async def test_a_page_size_without_scrape_top_is_named_as_unused(
    door: Door, size: int | None, told: bool
) -> None:
    door.list("/n1")
    given: dict[str, Any] = {"max_chars_each": size} if size else {}
    text = await door.text(**given)
    assert ("max_chars_each needs scrape_top" in text) is told
    assert FACT in text


@pytest.mark.parametrize("fallback", [None, False, True])
async def test_the_pages_read_for_passages_never_use_the_paid_fallback(
    door: Door, fallback: bool | None
) -> None:
    door.list("/n1", "/n2")
    given: dict[str, Any] = {} if fallback is None else {"fallback": fallback}
    await door.text(**given)
    assert door.reader.reads
    assert {options.fallback for _, options in door.reader.reads} == {False}


@pytest.mark.parametrize("fallback", [None, False, True])
async def test_scrape_top_keeps_its_own_reply_and_the_callers_fallback(
    door: Door, fallback: bool | None
) -> None:
    urls = door.list("/n1", "/n2")
    given: dict[str, Any] = {} if fallback is None else {"fallback": fallback}
    text = await door.text(scrape_top=1, max_chars_each=3000, **given)
    assert text.startswith("Search: ") and "max_chars_each" not in text
    assert [(url, options.fallback) for url, options in door.reader.reads] == [(urls[0], fallback)]


async def test_deep_keeps_the_listing_it_reordered(door: Door) -> None:
    door.list("/n1", "/n2")
    text = await door.text(deep=True)
    assert text.startswith("Search: ") and text.count("Page: ") == 2


async def test_a_category_search_answers_with_passages_from_its_engines(door: Door) -> None:
    door.list("/n1")
    assert FACT in await door.text(categories="news")
    assert {engine for engine, _ in door.backend.asked} == {"daily"}


async def test_batch_search_lists_addresses_and_reads_no_page(door: Door) -> None:
    urls = door.list("/n1", "/n2")
    text = await door.text("batch_search", queries=[QUERY])
    assert all(url in text for url in urls) and not door.reader.reads


async def test_an_explicit_comparison_still_searches_each_item(door: Door) -> None:
    door.list("/n1")
    await door.text(query="Compare the capacity of Alba kettle, Bosco kettle and Cirro kettle")
    assert len({asked for _, asked in door.backend.asked}) == 3


async def test_the_command_line_gets_the_passages_and_json_the_listing(door: Door) -> None:
    door.list("/n1")
    listing = await door.command_line(json_output=True)
    assert '"engine_ranks"' in listing and not door.reader.reads
    assert FACT in await door.command_line(json_output=False)


async def test_skipped_words_cost_a_short_mark(door: Door) -> None:
    (url,) = door.list("/n1")
    filler = "\n\n".join(f"Paragraph {i} tells about garden walls. " * 9 for i in range(90))
    door.reader.pages[url] = f"{FACT}\n\n{filler}\n\nA copper kettle capacity of 12 is rare."
    text = await door.text()
    assert "\n[…]\n" in text and "words skipped" not in text
    assert re.search(r"[\d,]+ page words omitted", text)


async def test_unreadable_pages_do_not_log_a_working_search_as_failed(
    door: Door, caplog: pytest.LogCaptureFixture
) -> None:
    door.list("/n1", "/n2", read=0)
    with caplog.at_level(logging.INFO, logger="kettle"):
        await door.text()
    logged = [r.msg for r in caplog.records if isinstance(r.msg, dict)]
    fields = next(m for m in logged if m.get("operation") == "search")
    assert (fields["tier"], fields["status"]) == ("search", "ok")
    assert fields["pages_read"] == 0
