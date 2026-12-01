"""Pages returned only by off-topic engines are left out, with honest notices and health."""

import asyncio
import re
from pathlib import Path

import httpx
from starlette.requests import Request

from hearth.caller import replying
from hearth.config import PolicySettings, SearchSettings, Settings
from hearth.daemon import evidence_answer
from hearth.daemon.schemas import EvidenceRequest
from hearth.evidence import render as render_evidence
from hearth.models import EngineHealth, SearchOptions, SearchResponse
from hearth.policy import PolicyGate
from hearth.search import SearxngClient
from hearth.search.fusion import EngineList
from hearth.search.parsing import RawResult
from hearth.search.topic import OFF_TOPIC, content_terms, off_topic_engines
from hearth.search_output import render_batch_search, render_search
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


def test_every_engine_off_topic_is_caught_while_short_queries_leave_all_alone() -> None:
    assert off_topic_engines(QUERY, [engine_list("a", JUNK), engine_list("b", JUNK)]) == {"a", "b"}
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
        }
    )
    try:
        response = await client.search(QUERY, SearchOptions(engines="yahoo,naver", max_results=8))
        with_lang = await client.search(
            QUERY, SearchOptions(engines="yahoo,naver", max_results=8, lang="uk")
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


async def test_no_next_step_notice_when_at_least_three_on_topic_results_remain() -> None:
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
    assert response.warnings == (
        "2 results from b were left out: none shared a topic word with the query.",
    )
    assert "b: off-topic for this query; a: ok; c: ok" in render_search(response, 1000)


async def test_every_engine_off_topic_lists_nothing_and_says_so() -> None:
    more_junk = [
        {"title": "Easy Fish Tacos Recipe", "url": "https://recipes.example/fish-tacos"},
        {"title": "Used Truck Listings", "url": "https://autos.example/trucks"},
    ]
    client = _mock_client({"a": JUNK, "b": more_junk})
    try:
        response = await client.search(QUERY, SearchOptions(engines="a,b", max_results=8))
    finally:
        await client.close()

    assert response.results == ()
    assert response.degraded
    with replying("cli", "search"):
        rendered = render_search(response)
    assert (
        "WARNING: search is degraded; every requested engine was off-topic for this query."
        in rendered
    )
    assert (
        "Warning: 4 results from a and b were left out: none shared a topic word with the query."
        in rendered
    )
    assert (
        "Warning: No on-topic results remained. Try a --lang value, or fewer or different words."
        in rendered
    )
    assert "Zero results." in rendered
    assert "Engine health: a: off-topic for this query; b: off-topic for this query" in rendered
    assert "lights.example" not in rendered and "recipes.example" not in rendered


async def test_degraded_warning_agrees_with_engine_health() -> None:
    # Reviewer reproduction shape: ddg ok (empty), yandex unresponsive (timeout),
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
    expected_degraded = (
        "WARNING: search is degraded; 1 of 4 engines was unresponsive "
        "and 1 was off-topic for this query."
    )
    assert expected_degraded in rendered
    assert "at least half the requested engines failed" not in rendered
    assert (
        "Warning: 7 results from yahoo were left out: none shared a topic word with the query."
        in rendered
    )
    assert (
        "Warning: Only 1 result remained. Try a --lang value, or fewer or different words."
        in rendered
    )
    assert rendered.endswith(
        "Engine health: duckduckgo web: ok; yandex: unresponsive (timeout); "
        "yahoo: off-topic for this query; naver: ok"
    )

    # Pure unresponsive degradation keeps the exact historical wording.
    unresponsive_only = SearchResponse(
        query="postgres locks",
        engines=(
            EngineHealth(name="a", ok=True),
            EngineHealth(name="b", ok=False, reason="timeout"),
        ),
    )
    assert render_search(unresponsive_only).startswith(
        "WARNING: search is degraded; at least half the requested engines failed.\n"
    )
    # Partial off-topic without unresponsive engines names only off-topic.
    partial_off = SearchResponse(
        query="postgres locks",
        engines=(
            EngineHealth(name="a", ok=True),
            EngineHealth(name="b", ok=True),
            EngineHealth(name="c", ok=False, reason=OFF_TOPIC),
            EngineHealth(name="d", ok=False, reason=OFF_TOPIC),
        ),
    )
    assert render_search(partial_off).startswith(
        "WARNING: search is degraded; 2 of 4 engines were off-topic for this query.\n"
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
        response = await client.search("PostgreSQL advisory locks", SearchOptions(engines="a,b"))
    finally:
        await client.close()

    assert not response.warnings and not response.degraded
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
    client = _mock_client({"a": [ON_TOPIC[0]], "b": JUNK}, engine=engine)
    all_bad = _mock_client({"a": JUNK, "b": JUNK}, engine=engine)
    try:
        deep = await client.search(QUERY, SearchOptions(engines="a,b", deep=True, max_results=8))
        deep_empty = await all_bad.search(
            QUERY, SearchOptions(engines="a,b", deep=True, max_results=8)
        )
        batch = await client.batch_search((QUERY,), SearchOptions(engines="a,b", max_results=8))
    finally:
        await client.close()
        await all_bad.close()

    # Deep search neither lists nor scrapes off-topic-only pages.
    assert [r.url for r in deep.results] == [good_url]
    assert engine.visited == [good_url]
    assert deep_empty.results == () and engine.visited == [good_url]
    assert deep_empty.warnings == (
        "2 results from a and b were left out: none shared a topic word with the query.",
        "No on-topic results remained. Try a lang value, or fewer or different words.",
    )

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
    ev_search = _mock_client({"a": [ON_TOPIC[0]], "b": [shared_junk], "c": [shared_junk]})
    empty_ev_search = _mock_client({"b": [shared_junk], "c": [shared_junk]})

    async def receive() -> dict[str, str]:
        await asyncio.Event().wait()
        return {"type": "http.disconnect"}

    try:
        ev_reply = await evidence_answer.run(
            ev_engine,
            gate,
            EvidenceRequest(cwd=str(tmp_path), query=QUERY, options=SearchOptions(engines="b,c,a")),
            Request({"type": "http"}, receive),
            ev_search,
        )
        empty_ev = await evidence_answer.run(
            ev_engine,
            gate,
            EvidenceRequest(cwd=str(tmp_path), query=QUERY, options=SearchOptions(engines="b,c")),
            Request({"type": "http"}, receive),
            empty_ev_search,
        )
    finally:
        await ev_search.close()
        await empty_ev_search.close()

    assert [r.url for r in ev_reply.search.results] == [good_url]
    assert ev_engine.visited == [good_url]
    assert empty_ev.search.results == () and empty_ev.pages == ()
    docs = tuple(p.document for p in ev_reply.pages if p.document is not None)
    with replying("cli", "evidence"):
        ev_text = render_evidence(ev_reply.search, docs, QUERY, 4000)
        empty_ev_text = render_evidence(empty_ev.search, (), QUERY, 4000)
    assert "1 result from b and c was left out" in ev_text and "--lang" in ev_text
    assert "No on-topic results remained. Try a --lang value," in empty_ev_text
    with replying("mcp", "evidence"):
        ev_mcp = render_evidence(empty_ev.search, (), QUERY, 4000)
    assert "Try a lang value," in ev_mcp and "--lang" not in ev_mcp
