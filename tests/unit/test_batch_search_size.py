"""A batch_search reply gives every query its place inside what agent programs keep."""

import re

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from hearth.mcp import server as mcp_server
from hearth.models import EngineHealth, SearchResponse, SearchResult
from hearth.output.render import render_batch_search, render_search
from hearth.search.batch_output import DEFAULT_CHARS, MAX_CHARS, MIN_CHARS
from hearth.search.snippet_parts import SnippetParts, joined
from hearth.tools.caller import replying
from hearth.tools.requests import BatchSearchRequest
from tests.support.fake_engine import page
from tests.support.reply_service import installed_replies

HEALTH = (
    EngineHealth(name="alpha", ok=True),
    EngineHealth(name="beta", ok=False, reason="parsing error"),
    EngineHealth(name="gamma", ok=True),
)


def url(q: int, r: int) -> str:
    return f"https://site{r}.example/guides/kettle-{q}/care-and-cleaning-{r}"


def passage(q: int, r: int) -> str:
    filler = " ".join(f"Step {n} covers the lid, the spout and the handle." for n in range(20))
    return f"{filler}\n\nKettle model {q} needs descaling after {q}{r}7 boils.\n\n{filler[:120]}"


def response(q: int, *, deep: bool = True, pages: int = 2, results: int = 10) -> SearchResponse:
    listed = []
    for r in range(1, results + 1):
        quote = f"Kettle model {q}, source {r}. " + "How to clean and store a kettle at home. " * 7
        parts = SnippetParts(quote, passage(q, r) if deep and r <= 5 else "")
        text = f"# Care\n\n{passage(q, r)}\n\n" + "\n\n".join(
            f"Kettle note {n} for page {q}-{r}: rinse, dry and store it open." for n in range(150)
        )
        listed.append(
            SearchResult(
                title=f"Kettle {q} care guide {r}",
                url=url(q, r),
                snippet=joined(parts),
                document=page(url(q, r), text=text) if r <= pages else None,
            )
        )
    return SearchResponse(
        query=f"kettle model {q} descaling boils", results=tuple(listed), engines=HEALTH
    )


def sections(reply: str, count: int) -> list[str]:
    starts = [reply.index(f"Search: kettle model {q} ") for q in range(1, count + 1)]
    assert starts == sorted(starts)
    return [reply[a:b] for a, b in zip(starts, [*starts[1:], len(reply)], strict=True)]


@pytest.mark.parametrize("count", [2, 5, 10])
@pytest.mark.parametrize("deep", [True, False])
def test_every_query_shows_its_best_results_and_strongest_passage(count: int, deep: bool) -> None:
    reply = render_batch_search([response(q, deep=deep) for q in range(1, count + 1)], 4000)
    assert len(reply) <= DEFAULT_CHARS < 20_000
    assert ("Shortened to fit 18,000 characters: " in reply) == (deep or count > 2)
    for q, section in enumerate(sections(reply, count), 1):
        # The address is whole, and the sentence that answers survives a shorter passage.
        assert f"1. Kettle {q} care guide 1\n   {url(q, 1)}\n" in section
        assert f"needs descaling after {q}17 boils" in section
        assert "beta: unresponsive (parsing error)" in section
        listed = re.findall(r"^(\d+)\. Kettle", section, re.M)
        assert len(listed) >= (2 if count == 10 else 5)
        assert listed == sorted(listed, key=int)
        if len(listed) < 10:
            assert "results " in section[section.index("Left out to fit: ") :]


def test_a_batch_that_fits_is_unchanged_and_a_short_query_leaves_its_room() -> None:
    small = [response(q, deep=False, pages=0, results=3) for q in (1, 2)]
    reply = render_batch_search(small)
    assert "Left out" not in reply and "Shortened" not in reply
    hidden = re.compile(r"token=[0-9a-f]{32}")
    whole = "\n\n".join(render_search(r) for r in small)
    assert hidden.sub("", reply) == hidden.sub("", whole)

    # The long query takes the room the short one leaves; the short one is whole.
    reply = render_batch_search([small[0], response(2, results=40)], 4000)
    first, second = sections(reply, 2)
    assert "Shortened to fit 18,000 characters: 1 of 2" in reply and "Left out" not in first
    assert len(second) > DEFAULT_CHARS // 2


def test_more_is_shown_when_asked_and_the_most_stays_bounded() -> None:
    batch = [response(q) for q in range(1, 6)]
    default = render_batch_search(batch, 4000)
    most = render_batch_search(batch, 4000, MAX_CHARS)
    assert DEFAULT_CHARS < len(most) <= MAX_CHARS
    assert most.count("Page passage: ") == 25 > default.count("Page passage: ")
    assert "pass max_chars (up to 60,000)" in default
    with replying("cli", "batch-search"):
        assert "pass --max-chars (up to 60,000)" in render_batch_search(batch, 4000)


def test_long_fields_and_failed_queries_stay_inside_the_least_size() -> None:
    long = SearchResult(title="t" * 900, url="https://example.com/" + "a" * 1100, snippet="s" * 900)
    short = SearchResult(title="Short", url="https://example.com/short", snippet="A fact.")
    batch = [
        SearchResponse(
            query=f"{q} " + "word " * 700,
            results=(long, short),
            engines=HEALTH,
            warnings=("w" * 900,) * 4,
        )
        for q in range(9)
    ]
    batch.append(SearchResponse(query="gone", error="No answer from the service." * 100))
    reply = render_batch_search(batch, 4000, MIN_CHARS)
    assert len(reply) <= MIN_CHARS
    assert all(f"Search: {q} word" in reply for q in range(9))
    # Half an address opens nothing: the result is whole, or left out and named, and the next
    # one is shown.
    assert set(re.findall("a{4,}", reply)) <= {"a" * 1100}
    assert reply.count("https://example.com/short\n") == 9
    assert reply.count("Left out to fit: results 1.") >= 7
    assert "Status: ERROR" in reply


async def test_tool_passes_the_reply_size_and_refuses_one_too_small(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def batch(body: BatchSearchRequest) -> tuple[SearchResponse, ...]:
        return tuple(response(int(q)) for q in body.queries)

    installed_replies(monkeypatch, batch_search=batch)
    lengths = []
    for extra in ({}, {"max_chars": 40_000}):
        result = await mcp_server.server.call_tool(
            "batch_search", {"queries": list("12345"), "max_chars_each": 4000, **extra}
        )
        lengths.append(len(result.content[0].text))
    assert lengths[0] <= DEFAULT_CHARS < lengths[1] <= 40_000
    with pytest.raises(ToolError, match="max_chars"):
        await mcp_server.server.call_tool("batch_search", {"queries": ["1"], "max_chars": 500})
