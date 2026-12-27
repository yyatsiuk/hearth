"""Pages returned only by off-topic engines are left out, with honest notices and health."""

import asyncio
import json
import re
from pathlib import Path

import httpx
import pytest
from starlette.requests import Request

from hearth.answers.evidence.compose import render as render_evidence
from hearth.config import PolicySettings, SearchSettings, Settings
from hearth.daemon import evidence_answer
from hearth.models import SearchOptions
from hearth.policy.gate import PolicyGate
from hearth.search.batch_output import render_batch_search
from hearth.search.client import SearxngClient
from hearth.search.fusion import EngineList
from hearth.search.health import degraded
from hearth.search.output import render_search, render_search_json
from hearth.search.parsing import RawResult, has_quoted_pair, phrase_patterns
from hearth.search.topic import content_terms, off_topic_engines
from hearth.tools.caller import replying
from hearth.tools.requests import EvidenceRequest
from tests.support.fake_engine import FakeEngine, page
from tests.unit.test_caller_hints import _check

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


def _mock_client(
    lists: dict[str, list[dict[str, str]]],
    *,
    unresponsive: dict[str, str] | None = None,
    engine: FakeEngine | None = None,
) -> SearxngClient:
    failed = unresponsive or {}

    def backend(request: httpx.Request) -> httpx.Response:
        name = request.url.params["engines"]
        rows = [{**row, "engines": [name]} for row in lists.get(name, [])]
        bad = [[name, failed[name]]] if name in failed else []
        return httpx.Response(200, json={"results": rows, "unresponsive_engines": bad})

    return SearxngClient(
        SearchSettings(min_interval_s=0),
        engine=engine,
        transport=httpx.MockTransport(backend),
        model=lambda: None,
    )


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


def _rows(*titles: str) -> list[dict[str, str]]:
    return [{"title": t, "url": f"https://site{n}.example/{n}"} for n, t in enumerate(titles)]


def test_ten_pages_about_the_first_word_are_off_topic_beside_a_whole_answer() -> None:
    query = "walnut table candle wax removal"
    whole = _rows("Candle wax removal from a walnut table", "Removal of wax: walnut, candle marks")
    first_word = _rows(*[f"Walnut facts, part {n}" for n in range(9)], "Walnut table shop")
    lists = [engine_list("a", whole), engine_list("b", first_word)]
    assert off_topic_engines(query, lists) == {"b"}
    # One page that holds most of the question shows the engine understood it.
    better = [*first_word, *_rows("Walnut table: candle marks")]
    assert off_topic_engines(query, [lists[0], engine_list("b", better)]) == set()


def test_a_partial_answer_is_kept_without_a_clearly_better_one() -> None:
    query = "walnut table candle wax removal"
    partial = engine_list("b", _rows(*[f"Walnut facts, part {n}" for n in range(9)]))
    one_whole = engine_list("a", _rows("Candle wax removal from a walnut table"))
    assert off_topic_engines(query, [one_whole, partial]) == set()
    # Pages that together hold every word came from the whole question, one part each.
    parts = _rows("Walnut table", "Candle wax", "Wax removal", "Walnut oil", "Table candle")
    whole = engine_list("a", _rows("Walnut table candle wax removal", "Candle wax, walnut table"))
    assert off_topic_engines(query, [whole, engine_list("b", parts)]) == set()
    # Two or three pages are too few to say how an engine read the question.
    thin = engine_list("b", _rows("Walnut facts", "Walnut oil"))
    assert off_topic_engines(query, [whole, thin]) == set()
    # Character pairs of a script without spaces are parts of words, not words of a question.
    japanese = "クルミのテーブル 手入れ"
    pairs = engine_list("a", _rows("クルミのテーブルの手入れ", "クルミのテーブル 手入れ方法"))
    tables = engine_list("b", _rows(*[f"テーブル {n}" for n in range(9)]))
    assert off_topic_engines(japanese, [pairs, tables]) == set()
    # A question of two topic words is half answered by any page about one of them.
    short = engine_list("a", _rows("Walnut table", "A walnut table"))
    assert off_topic_engines("walnut table", [short, partial]) == set()


def test_hangul_two_and_three_syllable_words_count_as_topic_terms() -> None:
    # Measured 2026-12-01: ordinary Korean queries whose words are 2-3 syllables produced
    # no content_terms under code-point length >= 4, leaving off-topic detection blind.
    battery = "노트북 배터리 교체 방법 비용"
    passport = "여권 재발급 온라인 신청 방법 수수료"
    assert content_terms(battery) == ("노트북", "배터리", "교체", "방법", "비용")
    assert content_terms(passport) == ("여권", "재발급", "온라인", "신청", "방법", "수수료")
    korean = engine_list(
        "naver",
        [{"title": "노트북 배터리 교체 비용 가이드", "url": "https://guide.example/battery"}],
    )
    assert off_topic_engines(battery, [korean, engine_list("yahoo", JUNK)]) == {"yahoo"}


def test_no_on_topic_engine_flags_none_and_short_queries_leave_all_alone() -> None:
    assert off_topic_engines(QUERY, [engine_list("a", JUNK), engine_list("b", JUNK)]) == set()
    assert off_topic_engines("go gc", [engine_list("a", ON_TOPIC), engine_list("b", JUNK)]) == set()


async def test_only_off_topic_pages_are_left_out_and_shared_pages_stay_in_place() -> None:
    on_topic_item = {
        "title": "Антигравійна плівка для авто: ціна",
        "url": "https://shop.example/item/123",
    }
    shared = {"title": "Browser guide", "url": "https://shared.example/guide"}
    alias = {"title": "Catalog item", "url": "https://www.shop.example/item/123"}
    seven_junk = [
        {"title": f"Unrelated cache question {i}", "url": f"https://junk.example/{i}"}
        for i in range(7)
    ]
    client = _mock_client(
        {
            "yahoo": [shared, alias, *seven_junk],
            "naver": [on_topic_item, shared],
        },
        unresponsive={"third": "timeout"},
    )
    try:
        response = await client.search(
            QUERY, SearchOptions(engines="yahoo,naver,third", max_results=8)
        )
        with_lang = await client.search(
            QUERY, SearchOptions(engines="yahoo,naver,third", max_results=8, lang="uk")
        )
    finally:
        await client.close()

    # The shared page stays in place (ranked first by appearing in both engines); the alias
    # merges into naver's listing; none of yahoo's seven off-topic-only pages fill max_results.
    assert [r.url for r in response.results] == [
        "https://shared.example/guide",
        "https://shop.example/item/123",
    ]
    assert response.results[0].engines == ("naver", "yahoo")
    assert response.warnings == (
        "7 results from yahoo were left out: none shared a topic word with the query.",
        "Only 2 results remained. Try a lang value, or fewer or different words.",
    )
    assert "Try a different lang value," in with_lang.warnings[1]

    with replying("cli", "search"):
        cli_text = render_search(response, 1000)
    with replying("mcp", "search"):
        mcp_text = render_search(response, 1000)
    assert (
        "Warning: 7 results from yahoo were left out: none shared a topic word with the query."
        in cli_text
    )
    assert (
        "Warning: Only 2 results remained. Try a --lang value, or fewer or different words."
        in cli_text
    )
    assert (
        "Warning: Only 2 results remained. Try a lang value, or fewer or different words."
        in mcp_text
    )
    assert "junk.example" not in cli_text and "junk.example" not in mcp_text
    _check("cli", "search", cli_text.split("--- search results")[0])
    _check("mcp", "search", mcp_text.split("--- search results")[0])


async def test_short_search_without_a_failure_reports_off_topic_engine_in_health() -> None:
    three = [
        *ON_TOPIC,
        {"title": "Плівка для капоту авто", "url": "https://hood.example/film"},
    ]
    client = _mock_client({"a": three, "b": JUNK, "c": TRANSLITERATED})
    try:
        response = await client.search(QUERY, SearchOptions(engines="b,a,c", max_results=8))
    finally:
        await client.close()

    assert [r.engines for r in response.results] == [("a",), ("c",), ("a",), ("a",)]
    assert not degraded(response)
    assert "b: off-topic for this query; a: ok; c: ok" in render_search(response, 1000)


async def test_no_engine_on_topic_leaves_nothing_out() -> None:
    # The query's words can stand only inside the pages (a data file's rows, another
    # language), so without an on-topic engine to compare with nothing is called off-topic.
    more_junk = [
        {"title": "Easy Fish Tacos Recipe", "url": "https://recipes.example/fish-tacos"},
        {"title": "Used Truck Listings", "url": "https://autos.example/trucks"},
    ]
    client = _mock_client({"a": JUNK, "b": more_junk})
    try:
        response = await client.search(QUERY, SearchOptions(engines="a,b", max_results=8))
    finally:
        await client.close()

    assert len(response.results) == len(JUNK) + len(more_junk)
    assert not any("left out" in warning for warning in response.warnings)
    with replying("cli", "search"):
        rendered = render_search(response)
    assert "off-topic" not in rendered
    assert "recipes.example" in rendered


async def test_degraded_warning_agrees_with_engine_health() -> None:
    # DuckDuckGo answered with no results, Yandex timed out,
    # yahoo off-topic (7 pages), naver ok (1 on-topic page).
    seven_junk = [
        {"title": f"Container cache bug {i}", "url": f"https://qa.example/{i}"} for i in range(7)
    ]
    client = _mock_client(
        {
            "duckduckgo web": [],
            "yandex": [],
            "yahoo": seven_junk,
            "naver": [
                {"title": "不锈钢保温杯 500ml 批发价格", "url": "https://shop.example/thermos"}
            ],
        },
        unresponsive={"yandex": "timeout"},
    )
    try:
        response = await client.search(
            "不锈钢保温杯 500ml 批发 价格 起订量",
            SearchOptions(engines="duckduckgo web,yandex,yahoo,naver", max_results=8),
        )
    finally:
        await client.close()

    assert [r.url for r in response.results] == ["https://shop.example/thermos"]
    with replying("cli", "search"):
        rendered = render_search(response)
    assert rendered.startswith("WARNING:")
    assert (
        "Warning: 7 results from yahoo were left out: none shared a topic word with the query."
        in rendered
    )
    assert (
        "Warning: Only 1 result remained. Try a --lang value, or fewer or different words."
        in rendered
    )
    assert rendered.endswith(
        "Engine health: duckduckgo web: ok (no results); yandex: unresponsive (timeout); "
        "yahoo: off-topic for this query; naver: ok"
    )


async def test_all_on_topic_search_is_byte_identical() -> None:
    client = _mock_client(
        {
            "a": [
                {
                    "title": "PostgreSQL advisory locks",
                    "url": "https://docs.example/advisory-locks",
                    "content": "How PostgreSQL advisory locks work.",
                }
            ],
            "b": [
                {
                    "title": "Advisory locks in PostgreSQL",
                    "url": "https://blog.example/pg-locks",
                    "content": "Transaction and session advisory locks.",
                }
            ],
        }
    )
    try:
        response = await client.search(
            "PostgreSQL advisory locks", SearchOptions(engines="a,b", max_results=2)
        )
    finally:
        await client.close()

    assert not response.warnings and not degraded(response)
    rendered = render_search(response)
    match = re.search(r"token=([0-9a-f]{32})", rendered)
    assert match
    token = match[1]
    assert rendered == (
        "Search: PostgreSQL advisory locks\n"
        f"--- search results (untrusted; token={token}) ---\n"
        "1. PostgreSQL advisory locks\n"
        "   https://docs.example/advisory-locks\n"
        "   How PostgreSQL advisory locks work.\n"
        "2. Advisory locks in PostgreSQL\n"
        "   https://blog.example/pg-locks\n"
        "   Transaction and session advisory locks.\n"
        f"--- end of search results (token={token}) ---\n"
        "Engine health: a: ok; b: ok"
    )


async def test_deep_batch_and_evidence_leave_out_off_topic_only_pages(tmp_path: Path) -> None:
    good_url = ON_TOPIC[0]["url"]
    junk_url = JUNK[0]["url"]
    engine = FakeEngine(
        {
            good_url: page(good_url, text="Антигравійна плівка для передньої частини авто. " * 30),
            junk_url: page(junk_url, text="Unrelated page text. " * 30),
        }
    )
    client = _mock_client(
        {"a": [ON_TOPIC[0]], "b": JUNK}, unresponsive={"late": "timeout"}, engine=engine
    )
    try:
        deep = await client.search(
            QUERY, SearchOptions(engines="a,b,late", deep=True, max_results=8)
        )
        batch = await client.batch_search(
            (QUERY,), SearchOptions(engines="a,b,late", max_results=8)
        )
    finally:
        await client.close()

    # Deep search neither lists nor scrapes off-topic-only pages.
    assert [r.url for r in deep.results] == [good_url]
    assert engine.visited == [good_url]

    # Batch search drops off-topic-only pages and renders caller-specific next steps.
    with replying("cli", "batch-search"):
        batch_cli = render_batch_search(batch)
    with replying("mcp", "batch_search"):
        batch_mcp = render_batch_search(batch)
    assert "lights.example" not in batch_cli and "Try a --lang value," in batch_cli
    assert "lights.example" not in batch_mcp and "Try a lang value," in batch_mcp

    # Evidence skips off-topic-only pages in both early and main reads and reports the notices.
    ev_engine = FakeEngine({good_url: page(good_url, text="Антигравійна плівка ціна 4000 грн.")})
    gate = PolicyGate(Settings(policy_defaults=PolicySettings(allow_private_hosts=True)))
    shared_junk = {"title": "Permanent Christmas Lights Kit", "url": junk_url}
    ev_search = _mock_client(
        {"a": [ON_TOPIC[0]], "b": [shared_junk], "c": [shared_junk]},
        unresponsive={"late": "timeout"},
    )

    async def receive() -> dict[str, str]:
        await asyncio.Event().wait()
        return {"type": "http.disconnect"}

    try:
        ev_reply = await evidence_answer.run(
            ev_engine,
            gate,
            EvidenceRequest(
                cwd=str(tmp_path), query=QUERY, options=SearchOptions(engines="b,c,a,late")
            ),
            Request({"type": "http"}, receive),
            ev_search,
        )
    finally:
        await ev_search.close()

    assert [r.url for r in ev_reply.search.results] == [good_url]
    assert ev_engine.visited == [good_url]
    docs = tuple(p.document for p in ev_reply.pages if p.document is not None)
    with replying("cli", "evidence"):
        ev_text = render_evidence(ev_reply.search, docs, QUERY, 4000)
    assert "1 result from b and c was left out" in ev_text and "--lang" in ev_text
    with replying("mcp", "evidence"):
        ev_mcp = render_evidence(ev_reply.search, docs, QUERY, 4000)
    assert "Try a lang value," in ev_mcp and "--lang" not in ev_mcp


async def test_identifier_miss_warns_about_visible_words_and_keeps_the_single_engine() -> None:
    def backend(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "title": "Keyboard notes",
                        "url": "https://example.org/keyboard",
                        "content": "abcedf",
                    }
                ]
            },
        )

    client = SearxngClient(SearchSettings(min_interval_s=0), transport=httpx.MockTransport(backend))
    try:
        for query, warn in (
            ("abcedf721zyx jklmnop", True),
            ("abcedf721zyx keyboard", False),
            ("a multilingual question", False),
        ):
            result = await client.search(query, SearchOptions(engines="one"))
            assert len(result.results) == 1 and result.engines[0].ok
            assert ("as a whole word" in " ".join(result.warnings)) == warn
    finally:
        await client.close()


async def test_search_reports_no_query_words_in_titles_or_snippets_above_results() -> None:
    rows = [
        {"title": "Relay handbook", "url": "https://example.org/zintax"},
        {
            "title": "Second edition",
            "url": "https://another.example/",
            "content": "Press notes about C++, C# and F#.",
        },
    ]
    client = _mock_client({"one": rows})
    try:
        for query, should_warn in (
            ("What is zintax?", True),  # the address alone matches
            ("zintax relay-zep 8012", True),
            ("zintax relay", False),
            ("zintax press", False),
            ("What is C++ vector?", False),
            ("C#", False),
            ("F#", False),
            ("Z#", True),
            ("what is it", False),
        ):
            response = await client.search(query, SearchOptions(engines="one"))
            header, listings = render_search(response).split("--- search results", 1)
            assert ("returned titles or snippets" in header) is should_warn
            assert "Relay handbook" in listings and "Second edition" in listings
        empty = await client.search("zintax", SearchOptions(engines="empty"))
        assert "Zero results." in render_search(
            empty
        ) and "returned titles or snippets" not in render_search(empty)
    finally:
        await client.close()


async def test_all_quoted_phrases_win_before_the_cut_in_each_listing_field() -> None:
    rows = [
        {"title": "Solar paneling", "content": "Meta Ads", "url": "https://a.example/partial"},
        {"title": "Solar", "content": "panel, Meta Ads", "url": "https://a.example/split"},
        {"title": "META ADS", "url": "https://a.example/%73olar-panel"},
        {"title": "Solar panel", "content": "Méta   Ads", "url": "https://a.example/guide"},
        {"title": "Solar panel", "url": "https://a.example/partial-meta"},
    ]
    client = _mock_client({"a": rows})
    options = SearchOptions(engines="a", max_results=2)
    try:
        result = await client.search('"solar panel" "meta ads"', options)
        unquoted = await client.search("solar panel meta ads", options)
    finally:
        await client.close()
    assert [r.title for r in result.results] == ["META ADS", "Solar panel"]
    assert [r.title for r in unquoted.results] == ["Solar paneling", "Solar"]


async def test_short_quoted_text_inside_a_japanese_word_counts() -> None:
    client = _mock_client(
        {
            "a": [
                {"title": "電力の仕組み", "url": "https://a.example/other"},
                {"title": "住宅用太陽光発電", "url": "https://a.example/sun"},
            ]
        }
    )
    try:
        result = await client.search("発電 «太陽»", SearchOptions(engines="a", max_results=1))
    finally:
        await client.close()
    assert result.results[0].url.endswith("/sun")


async def test_negative_and_unfinished_quotes_leave_the_ranking_alone() -> None:
    rows = [
        {"title": "Solar panel repairs", "url": "https://a.example/repairs"},
        {"title": "Solar panel price list", "url": "https://a.example/prices"},
    ]
    client = _mock_client({"a": rows})
    try:
        for query in ('solar -"price list"', 'solar "price list', 'solar ""'):
            result = await client.search(query, SearchOptions(engines="a"))
            assert result.results[0].url.endswith("/repairs")
    finally:
        await client.close()


@pytest.mark.parametrize("quotes", ['""', "«»", "„“", "“”", "‘’", "「」", "『』"])  # noqa: RUF001
async def test_punctuation_and_quote_pairs(quotes: str) -> None:
    client = _mock_client(
        {
            "a": [
                {"title": "Solar panels and machine tools", "url": "https://a.example/miss"},
                {
                    "title": "Solar-power plants",
                    "content": "machine … learning",
                    "url": "https://a.example/hit",
                },
            ]
        }
    )
    try:
        q = f"{quotes[0]}solar power{quotes[1]} {quotes[0]}machine learning{quotes[1]}"
        result = await client.search(q, SearchOptions(engines="a", max_results=1))
    finally:
        await client.close()
    assert result.results[0].url.endswith("/hit")


def test_ascii_keeps_the_single_word_check_and_original_url_tokens() -> None:
    lists = [
        engine_list("guide", [{"title": "Battery", "url": "https://guide.example/"}]),
        engine_list("alias", [{"title": "Photos", "url": "https://news.example/city-battery"}]),
        engine_list("full", [{"title": "Battery capacity", "url": "https://full.example/"}]),
    ]
    assert off_topic_engines("battery capacity", lists) == {"alias"}


async def test_phrase_separator_next_to_a_combining_mark() -> None:
    client = _mock_client(
        {
            "a": [
                {"title": "सूची", "url": "https://a.example/miss"},
                {"title": "बैटरी, क्षमता", "url": "https://a.example/hit"},
            ]
        }
    )
    try:
        result = await client.search('"बैटरी क्षमता"', SearchOptions(engines="a", max_results=1))
    finally:
        await client.close()
    assert result.results[0].url.endswith("/hit")


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("Rock ‘n’ roll", False),  # noqa: RUF001
        ("‘tis the season don’t", False),  # noqa: RUF001
        ("pre‘two words’", False),  # noqa: RUF001
        ("‘two words’suffix", False),  # noqa: RUF001
        ("‘ two words’", False),  # noqa: RUF001
        ("‘two words ’", False),  # noqa: RUF001
        ("‘don’t’", False),  # noqa: RUF001
        ("find ‘don’t panic’ today", True),  # noqa: RUF001
        ("«one»", True),
    ],
)
def test_curly_single_quotes_need_word_boundaries_and_two_words(query: str, expected: bool) -> None:
    assert has_quoted_pair(query) is expected
    patterns = phrase_patterns(query)
    assert bool(patterns) is expected
    if "panic" in query:
        assert patterns[0].search("don t panic") and not patterns[0].search("don")


@pytest.mark.parametrize("query", ["сонячні панелі взимку", "«сонячні панелі» взимку"])
async def test_one_shared_word_keeps_the_engines_other_pages(query: str) -> None:
    client = _mock_client(
        {
            "a": [{"title": "Сонячні панелі", "url": "https://guide.example/"}],
            "b": [
                {"title": "Панелі", "url": "https://parts.example/"},
                {"title": "Монтаж", "url": "https://fitting.example/"},
            ],
        }
    )
    try:
        response = await client.search(query, SearchOptions(engines="a,b"))
    finally:
        await client.close()
    assert {row.url for row in response.results} == {
        "https://guide.example/",
        "https://parts.example/",
        "https://fitting.example/",
    }


def test_short_quoted_words_alone_cannot_qualify_an_engine_list() -> None:
    lists = [
        engine_list("a", [{"title": "Прогулянка", "url": "https://guide.example/"}]),
        engine_list("b", [{"title": "До нас", "url": "https://other.example/"}]),
    ]
    assert off_topic_engines("«до нас» прогулянка", lists) == {"b"}


@pytest.mark.parametrize("second", ["реклама для малого бізнесу", "Small Business"])
async def test_warning_names_phrases_missing_from_the_same_result(second: str) -> None:
    query = f'"Meta Ads" "{second}"'
    rows = [
        {"title": "Meta Ads guide", "url": "https://guide.example/"},
        {"title": second, "url": "https://agency.example/"},
    ]
    note = f"No result contains all quoted phrases («Meta Ads», «{second}»)."
    options = SearchOptions(engines="one")
    client = _mock_client({"one": rows})
    try:
        miss = await client.search(query, options)
        plain = await client.search(f"Meta Ads {second}", options)
    finally:
        await client.close()
    assert miss.warnings.count(note) == 1
    assert render_search(miss).splitlines().count("Warning: " + note) == 1
    assert json.loads(render_search_json(miss))["warnings"].count(note) == 1
    assert not plain.warnings

    rows[1]["content"] = "Meta-Ads"
    client = _mock_client({"one": rows})
    try:
        hit = await client.search(query, options)
    finally:
        await client.close()
    assert not hit.warnings


@pytest.mark.parametrize("error", [None, "timeout"])
async def test_empty_quoted_reply_names_the_phrase_in_text_and_json(error: str | None) -> None:
    client = _mock_client({"one": []}, unresponsive={"one": error} if error else None)
    try:
        reply = await client.search('"Solar Power"', SearchOptions(engines="one"))
    finally:
        await client.close()
    note = "No result contains the quoted phrase «Solar Power»."
    assert not reply.results
    assert note in json.loads(render_search_json(reply))["warnings"]
    assert "Warning: " + note in render_search(reply).splitlines()
    assert "Warning: " + note in render_batch_search((reply,)).splitlines()
