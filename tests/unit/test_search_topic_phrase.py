"""A page that holds the quoted phrase stays when its engine is off-topic; its neighbours do not.

An engine is off-topic when none of its pages shares a topic word with the query. The topic
words skip words under four letters, so for `"Go GC" tuning` an engine that answers with the
exact "Go GC" page and an advertisement misses the only topic word, "tuning".
"""

import httpx
import pytest

from hearth.config import SearchSettings
from hearth.models import DocStats, Document, EngineHealth, SearchOptions
from hearth.search.client import SearxngClient
from hearth.search.forms import EngineOutcome, form_health
from hearth.search.health import coverage_issues
from hearth.search.parsing import SearchPayload, phrase_patterns
from hearth.search.topic import OFF_TOPIC, PHRASE_KEPT
from tests.support.fake_engine import FakeEngine, page

NOISE = "https://ads.test/store"
DECOY = "https://generic.test/reference"
GOLD = "https://docs.test/manual"
# Long enough that the page reads as a whole page, not a nearly empty one.
FILLER = (
    " Each diagram in the following sections is accompanied by a complete description and a"
    " worked example for every operation."
)


def _client(
    lists: dict[str, list[dict[str, str]]],
    *,
    deep_results: int = 10,
    engine: FakeEngine | None = None,
) -> SearxngClient:
    def backend(request: httpx.Request) -> httpx.Response:
        name = request.url.params["engines"]
        rows = [{**row, "engines": [name]} for row in lists.get(name, [])]
        return httpx.Response(200, json={"results": rows, "unresponsive_engines": []})

    return SearxngClient(
        SearchSettings(min_interval_s=0, deep_results=deep_results),
        engine=engine,
        transport=httpx.MockTransport(backend),
        model=lambda: None,
    )


def _exact_page(phrase: str, field: str) -> tuple[str, dict[str, str]]:
    """Where an engine's exact hit holds the phrase: its title, its excerpt or its address."""
    if field == "url":
        url = "https://docs.test/" + phrase.replace(" ", "-")
        return url, {"title": "Reference manual", "url": url}
    return GOLD, {"title": "Reference manual", "url": GOLD, field: f"{phrase} technical reference"}


def _document(url: str, text: str) -> Document:
    return page(url, text=text + FILLER).model_copy(
        update={"stats": DocStats(words=len((text + FILLER).split()))}
    )


@pytest.mark.parametrize("phrase", ["Go GC", "USB PD", "TLS 1.3"])
@pytest.mark.parametrize("field", ["title", "content", "url"])
async def test_an_off_topic_engine_keeps_only_the_page_that_holds_the_quoted_phrase(
    phrase: str, field: str
) -> None:
    gold, exact = _exact_page(phrase, field)
    ad = {"title": "Replacement parts", "url": NOISE}
    generic = {"title": "An introduction to tuning", "url": DECOY}
    client = _client({"a": [exact, ad], "b": [generic]})
    try:
        response = await client.search(f'"{phrase}" tuning', SearchOptions(engines="a,b"))
    finally:
        await client.close()

    assert [r.url for r in response.results] == [gold, DECOY]
    assert not any("No result contains" in w for w in response.warnings)
    assert response.engines == (
        EngineHealth(name="a", ok=True, reason=PHRASE_KEPT),
        EngineHealth(name="b", ok=True, reason=None),
    )
    assert response.topic_notes[0] == (
        "1 result from a was left out: none shared a topic word with the query."
    )


async def test_unrelated_rows_do_not_follow_the_page_that_holds_the_phrase() -> None:
    ads = [{"title": f"Replacement parts {i}", "url": f"https://ads.test/{i}"} for i in range(9)]
    exact = {"title": "Go GC technical reference", "url": GOLD}
    client = _client({"a": [*ads[:4], exact, *ads[4:]], "b": [{"title": "Tuning", "url": DECOY}]})
    try:
        response = await client.search('"Go GC" tuning', SearchOptions(engines="a,b"))
    finally:
        await client.close()

    assert [r.url for r in response.results] == [GOLD, DECOY]
    assert response.topic_notes[0].startswith("9 results from a were left out")


@pytest.mark.parametrize("field", ["title", "content", "url"])
async def test_a_deep_search_of_one_page_reads_the_exact_hit_not_the_generic_page(
    field: str,
) -> None:
    gold, exact = _exact_page("Go GC", field)
    engine = FakeEngine(
        {
            gold: _document(gold, "Go GC tuning is the subject of chapter seven. GOLDFINCH."),
            DECOY: _document(DECOY, "An introduction to tuning, limited to general principles."),
        }
    )
    client = _client(
        {
            "a": [exact, {"title": "Replacement parts", "url": NOISE}],
            "b": [{"title": "Tuning", "url": DECOY}],
        },
        deep_results=1,
        engine=engine,
    )
    try:
        response = await client.search('"Go GC" tuning', SearchOptions(engines="a,b", deep=True))
    finally:
        await client.close()

    assert engine.visited == [gold]
    assert response.results[0].url == gold
    assert "GOLDFINCH" in response.results[0].snippet
    assert NOISE not in [r.url for r in response.results]
    assert not any("No result contains" in w for w in response.warnings)


# Controls: what does not change.


@pytest.mark.parametrize("query", ["Go GC tuning", '-"Go GC" tuning'])
async def test_without_a_quoted_phrase_the_off_topic_engine_stays_out(query: str) -> None:
    exact = {"title": "Go GC technical reference", "url": GOLD}
    client = _client({"a": [exact], "b": [{"title": "Tuning", "url": DECOY}]})
    try:
        response = await client.search(query, SearchOptions(engines="a,b"))
    finally:
        await client.close()

    assert DECOY in [r.url for r in response.results]
    assert GOLD not in [r.url for r in response.results]
    assert response.engines[0] == EngineHealth(name="a", ok=False, reason=OFF_TOPIC)


async def test_a_page_holding_only_one_of_two_quoted_phrases_stays_out() -> None:
    client = _client(
        {
            "a": [{"title": "Go GC technical reference", "url": GOLD}],
            "b": [{"title": "Heap tuning basics", "url": DECOY}],
        }
    )
    try:
        response = await client.search('"Go GC" "heap tuning"', SearchOptions(engines="a,b"))
    finally:
        await client.close()

    assert [r.url for r in response.results] == [DECOY]
    assert response.engines[0] == EngineHealth(name="a", ok=False, reason=OFF_TOPIC)


async def test_an_on_topic_engine_keeps_every_page_and_its_plain_health() -> None:
    # `HTTP 429` has a four-letter word, so engine a is on topic and none of this applies.
    rows = [
        {"title": "HTTP 429 technical reference", "url": GOLD},
        {"title": "Replacement parts", "url": NOISE},
    ]
    client = _client({"a": rows, "b": [{"title": "An introduction to status", "url": DECOY}]})
    try:
        response = await client.search('"HTTP 429" status', SearchOptions(engines="a,b"))
    finally:
        await client.close()

    assert response.results[0].url == GOLD
    assert {r.url for r in response.results} == {GOLD, NOISE, DECOY}
    assert response.engines[0] == EngineHealth(name="a", ok=True, reason=None)
    assert response.topic_notes == ()


# An off-topic engine that repeats the quote (advertisements, a scraped list) keeps two pages.


def _repeats(phrase: str, count: int, host: str = "ads.test") -> list[dict[str, str]]:
    """Rows that repeat the quoted text, as an engine that is off-topic for the query lists them."""
    return [
        {"title": f"{phrase} deals {i}", "content": phrase, "url": f"https://{host}/{i}"}
        for i in range(count)
    ]


@pytest.mark.parametrize("phrase", ["Go GC", "the"])
async def test_an_off_topic_engine_that_repeats_the_quote_keeps_its_best_two_pages(
    phrase: str,
) -> None:
    ads = _repeats(phrase, 8)
    client = _client({"a": ads, "b": [{"title": "An introduction to tuning", "url": DECOY}]})
    try:
        response = await client.search(f'"{phrase}" tuning', SearchOptions(engines="a,b"))
    finally:
        await client.close()

    assert [r.url for r in response.results] == [ads[0]["url"], ads[1]["url"], DECOY]
    assert response.engines[0] == EngineHealth(name="a", ok=True, reason=PHRASE_KEPT)
    assert response.topic_notes[0] == (
        "6 results from a were left out: none shared a topic word with the query."
    )


@pytest.mark.parametrize("deep_results", [1, 10])
async def test_a_deep_search_reads_the_exact_hit_and_one_more_page_of_the_repeating_engine(
    deep_results: int,
) -> None:
    ads = _repeats("Go GC", 8)
    exact = {"title": "Go GC technical reference", "url": GOLD}
    engine = FakeEngine({GOLD: _document(GOLD, "Go GC tuning is the subject. GOLDFINCH.")})
    client = _client(
        {"a": [exact, *ads], "b": [{"title": "Tuning", "url": DECOY}]},
        deep_results=deep_results,
        engine=engine,
    )
    try:
        response = await client.search('"Go GC" tuning', SearchOptions(engines="a,b", deep=True))
    finally:
        await client.close()

    shown = [r.url for r in response.results]
    # The reads before the rerank: the exact hit first, then at most one more page of engine a.
    assert engine.visited[0] == GOLD
    assert len(engine.visited) == min(deep_results, 3)
    # After the rerank the same two places hold: a page that failed to read gives its place on.
    assert shown[0] == GOLD
    assert DECOY in shown
    assert len([url for url in shown if url.startswith("https://ads.test/")]) == 1
    assert response.topic_notes[0].startswith("7 results from a were left out")


async def test_aliases_of_one_page_take_one_of_the_two_places() -> None:
    ads = _repeats("Go GC", 3)
    exact = {"title": "Go GC technical reference", "url": GOLD}
    alias = {**exact, "url": "https://www.docs.test/manual"}
    client = _client({"a": [exact, alias, *ads], "b": [{"title": "Tuning", "url": DECOY}]})
    try:
        response = await client.search('"Go GC" tuning', SearchOptions(engines="a,b"))
    finally:
        await client.close()

    assert {r.url for r in response.results} == {GOLD, ads[0]["url"], DECOY}
    assert response.topic_notes[0].startswith("2 results from a were left out")


async def test_each_off_topic_engine_has_its_own_two_places() -> None:
    flood = _repeats("Go GC", 3)
    exact = {"title": "Go GC technical reference", "url": GOLD}
    other = {"title": "Replacement parts", "url": NOISE}
    client = _client({"a": flood, "c": [other, exact], "b": [{"title": "Tuning", "url": DECOY}]})
    try:
        response = await client.search('"Go GC" tuning', SearchOptions(engines="a,b,c"))
    finally:
        await client.close()

    assert {r.url for r in response.results} == {GOLD, flood[0]["url"], flood[1]["url"], DECOY}
    assert response.topic_notes[0].startswith("2 results from a and c were left out")


async def test_every_page_of_an_on_topic_engine_that_holds_the_quote_stays() -> None:
    rows = [
        {"title": f"Go GC tuning guide {i}", "url": f"https://docs.test/guide/{i}"}
        for i in range(5)
    ]
    client = _client({"a": rows, "b": [{"title": "An introduction to tuning", "url": DECOY}]})
    try:
        response = await client.search('"Go GC" tuning', SearchOptions(engines="a,b"))
    finally:
        await client.close()

    assert {r.url for r in response.results} == {r["url"] for r in rows} | {DECOY}
    assert response.engines[0] == EngineHealth(name="a", ok=True, reason=None)
    assert response.topic_notes == ()


async def test_pages_an_on_topic_engine_also_listed_are_not_counted_against_the_two() -> None:
    ads = _repeats("Go GC", 4)
    tuned = [{**row, "title": f"{row['title']} tuning"} for row in ads]
    client = _client({"a": ads, "b": tuned})
    try:
        response = await client.search('"Go GC" tuning', SearchOptions(engines="a,b"))
    finally:
        await client.close()

    assert {r.url for r in response.results} == {row["url"] for row in ads}
    assert response.topic_notes == ()


@pytest.mark.parametrize("engines", ["a", "a,b"])
async def test_without_an_on_topic_engine_every_page_stays(engines: str) -> None:
    lists = {"a": _repeats("Go GC", 5), "b": _repeats("Go GC", 4, host="more-ads.test")}
    client = _client(lists)
    try:
        response = await client.search('"Go GC" tuning', SearchOptions(engines=engines))
    finally:
        await client.close()

    wanted = {row["url"] for name in engines.split(",") for row in lists[name]}
    assert {r.url for r in response.results} == wanted
    assert response.topic_notes == ()


# Health, one form or several.


def _answered(engine: str, *rows: dict[str, str]) -> EngineOutcome:
    payload = SearchPayload.model_validate(
        {"results": [{**row, "engines": [engine]} for row in rows]}
    )
    return EngineOutcome(engine, payload)


def test_health_says_a_page_was_kept_when_only_another_form_held_the_phrase() -> None:
    exact = {"title": "Go GC technical reference", "url": GOLD}
    ad = {"title": "Replacement parts", "url": NOISE}
    off_topic = frozenset({"a"})
    phrases = phrase_patterns('"Go GC" tuning')

    health, _ = form_health(
        (_answered("a", ad),),
        (_answered("a", exact),),
        off_topic,
        phrases=phrases,
        uses_syntax=False,
        suggest_language=False,
    )
    assert health == (EngineHealth(name="a", ok=True, reason=PHRASE_KEPT),)

    for outcomes, quoted in (((_answered("a", ad),), phrases), ((_answered("a", exact),), ())):
        health, _ = form_health(
            outcomes,
            (),
            off_topic,
            phrases=quoted,
            uses_syntax=False,
            suggest_language=False,
        )
        assert health == (EngineHealth(name="a", ok=False, reason=OFF_TOPIC),)


async def test_exact_phrase_counts_as_a_contribution_when_a_third_engine_failed() -> None:
    client = _client(
        {
            "a": [{"title": "Go GC technical reference", "url": GOLD}],
            "b": [{"title": "Heap tuning basics", "url": DECOY}],
        }
    )
    try:
        result = await client.search('"Go GC" tuning', SearchOptions(engines="a,b", max_results=2))
    finally:
        await client.close()
    failed = EngineHealth(name="c", ok=False, reason="timeout")
    response = result.model_copy(update={"engines": (*result.engines, failed)})
    assert "only one engine contributed on-topic pages" not in coverage_issues(response)
