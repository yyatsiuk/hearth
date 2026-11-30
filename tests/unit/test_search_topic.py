"""An engine whose whole answer shares nothing with the query does not lead, and says so."""

import httpx

from hearth.models import SearchOptions
from hearth.search import SearxngClient
from hearth.search.fusion import EngineList
from hearth.search.parsing import RawResult
from hearth.search.topic import OFF_TOPIC, off_topic_engines
from hearth.search_output import render_search

QUERY = "антигравійна плівка передня частина авто ціна"
ON_TOPIC = [
    {"title": "Антигравійна плівка для авто: ціна", "url": "https://shop.example/ua/plivka"},
    {"title": "Плівки на передню частину авто", "url": "https://wrap.example/front"},
]
JUNK = [
    {"title": "Permanent Christmas Lights Kit", "url": "https://lights.example/kit"},
    {"title": "BAWDY Definition & Meaning", "url": "https://dictionary.example/bawdy"},
]
# Its title is in another language than the query; its address spells the query's words
# in Latin letters, so it is on topic.
TRANSLITERATED = [
    {"title": "Paint protection film prices", "url": "https://avto.example/antigraviyni-plivky"}
]


def engine_list(engine: str, rows: list[dict[str, str]]) -> EngineList:
    return EngineList(engine, tuple(RawResult(engines=(engine,), **row) for row in rows))


def test_an_engine_sharing_no_word_with_the_query_is_off_topic() -> None:
    lists = [engine_list("a", ON_TOPIC), engine_list("b", JUNK), engine_list("c", [])]
    assert off_topic_engines(QUERY, lists) == {"b"}


def test_a_title_in_another_language_or_script_is_not_off_topic() -> None:
    russian = [{"title": "Антигравийная пленка на авто", "url": "https://ru.example/plenka"}]
    for rows in (TRANSLITERATED, russian):
        assert (
            off_topic_engines(QUERY, [engine_list("a", ON_TOPIC), engine_list("c", rows)]) == set()
        )
    greek = [{"title": "Traditional recipe", "url": "https://food.example/recipe/mousakas"}]
    lists = [
        engine_list("a", [{"title": "Μουσακάς, συνταγή", "url": "https://gr.example/1"}]),
        engine_list("c", greek),
    ]
    assert off_topic_engines("μουσακάς συνταγή", lists) == set()


def test_inflections_match_and_the_querys_short_words_do_not() -> None:
    query = "как заменить термопасту на ноутбуке"
    on = engine_list(
        "a", [{"title": "Замена термопасты: как и когда", "url": "https://a.example/"}]
    )
    # Every page about the query's first word alone, as an engine answered on 2026-11-30.
    about_one_word = engine_list(
        "b", [{"title": "Запятая перед «как»", "url": "https://b.example"}]
    )
    assert off_topic_engines(query, [on, about_one_word]) == {"b"}


def test_nothing_is_off_topic_when_no_engine_or_no_word_can_tell() -> None:
    assert off_topic_engines(QUERY, [engine_list("a", JUNK), engine_list("b", JUNK)]) == set()
    assert off_topic_engines("go gc", [engine_list("a", ON_TOPIC), engine_list("b", JUNK)]) == set()


async def test_off_topic_pages_follow_the_rest_and_the_health_line_says_why() -> None:
    lists = {"a": ON_TOPIC, "b": JUNK, "c": TRANSLITERATED}

    def backend(request: httpx.Request) -> httpx.Response:
        engine = request.url.params["engines"]
        rows = [{**row, "engines": [engine]} for row in lists[engine]]
        return httpx.Response(200, json={"results": rows})

    client = SearxngClient(transport=httpx.MockTransport(backend), model=lambda: None)
    try:
        response = await client.search(QUERY, SearchOptions(engines="b,a,c"))
    finally:
        await client.close()
    # Engine b was asked first and would lead the formula's order; its pages come last. The
    # page with an English title (engine c) keeps its place among the on-topic ones.
    assert [r.engines for r in response.results] == [("a",), ("c",), ("a",), ("b",), ("b",)]
    assert [(e.name, e.ok, e.reason) for e in response.engines] == [
        ("b", False, OFF_TOPIC),
        ("a", True, None),
        ("c", True, None),
    ]
    assert "b: off-topic for this query; a: ok; c: ok" in render_search(response, 1000)
