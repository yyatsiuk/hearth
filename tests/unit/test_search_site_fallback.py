"""A site search that no engine answered on its host asks once more with the host as a word.

2026-12-19, SearXNG as packaged, `site:zakon.rada.gov.ua <Ukrainian words>`: Yahoo ignores the
operator (ten off-site pages), Yandex answers nothing, Naver lists one page that shares no
query word, and DuckDuckGo Web is sent the plain words. Hearth's host filter dropped every row.
The fake below answers each engine that way and, like the real one, answers the host given as a
plain word with the site's own pages.
"""

import asyncio
import time
from collections.abc import Callable

import httpx
import pytest
from evals.ranking.official import RecordedSearch

from hearth.config import SearchSettings
from hearth.models import SearchOptions, SearchResponse
from hearth.search import backend as backend_module
from hearth.search.client import SearxngClient
from hearth.search.forms import EngineOutcome, form_health
from hearth.search.health import FORM_PARTIAL_PREFIX
from hearth.search.output import render_search
from hearth.search.parsing import SearchPayload, host_form, site_content_words, site_filter

HOST = "zakon.example"
WORDS = "розклад потягів"
OFF_SITE = [
    {"url": "https://news.example/a", "title": "Новини дня", "content": "про інше"},
    {"url": "https://blog.example/b", "title": "Блог", "content": "теж про інше"},
]
FRONT_PAGE = [{"url": f"https://{HOST}/", "title": "Законодавство України", "content": ""}]
LAWS = [
    {
        "url": f"https://{HOST}/laws/show/1448-26",
        "title": "Розклад потягів на зиму",
        "content": "Розклад затверджено наказом.",
    },
    {
        "url": f"https://docs.{HOST}/laws/show/781-24",
        "title": "Наказ про розклад потягів",
        "content": "Нові рейси.",
    },
]
IMPOSTORS = [
    {"url": f"https://{HOST}.evil.example/x", "title": "Розклад потягів", "content": ""},
    {"url": f"https://not{HOST}/y", "title": "Розклад потягів", "content": ""},
]

Answer = Callable[[str], list[dict[str, str]]]


def ignores_site(q: str) -> list[dict[str, str]]:
    """Yahoo: the operator changes nothing, and the host as a plain word does not help."""
    return OFF_SITE


def front_page_only(q: str) -> list[dict[str, str]]:
    """Naver: `site:` lists one page with no query word; the host as a word lists the pages."""
    if "site:" in q:
        return FRONT_PAGE
    return [*LAWS, *IMPOSTORS, *OFF_SITE] if HOST in q else OFF_SITE


def silent_under_site(q: str) -> list[dict[str, str]]:
    """Yandex: nothing for `site:`; with the host as a plain word the pages."""
    if "site:" in q:
        return []
    return LAWS[:1] if HOST in q else OFF_SITE


def honours_site(q: str) -> list[dict[str, str]]:
    return LAWS if "site:" in q else OFF_SITE


def nothing_on_site(q: str) -> list[dict[str, str]]:
    return OFF_SITE


class Searxng:
    """Fake SearXNG that accepts only the request shapes hearth is meant to send."""

    def __init__(self, answers: dict[str, Answer]) -> None:
        self.answers = answers
        self.seen: dict[str, list[str]] = {name: [] for name in answers}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        params = request.url.params
        if request.url.path == "/config":  # a time window asks which engines can filter by date
            engines = [{"name": n, "categories": ["general"]} for n in self.answers]
            return httpx.Response(200, json={"engines": engines})
        assert request.url.path == "/search" and params["format"] == "json"
        assert params["pageno"] == "1" and set(params) <= {
            "format",
            "q",
            "pageno",
            "engines",
            "language",
            "time_range",
        }
        engine, q = params["engines"], params["q"]
        assert engine in self.answers, f"unasked engine {engine}"
        assert "  " not in q and q == q.strip(), q
        self.seen[engine].append(q)
        if engine == "limited":
            return httpx.Response(429)
        rows = [{**row, "engines": [engine]} for row in self.answers[engine](q)]
        return httpx.Response(200, json={"results": rows, "unresponsive_engines": []})


def zakon_engines() -> dict[str, Answer]:
    return {"yahoo": ignores_site, "naver": front_page_only, "yandex": silent_under_site}


async def search(
    backend: Searxng, query: str, options: SearchOptions | None = None
) -> tuple[list[str], list[str], tuple[str, ...]]:
    client = SearxngClient(SearchSettings(min_interval_s=0), transport=httpx.MockTransport(backend))
    try:
        reply = await client.search(
            query, options or SearchOptions(engines=",".join(backend.answers))
        )
    finally:
        await client.close()
    return [r.url for r in reply.results], [e.name for e in reply.engines if e.ok], reply.warnings


async def test_inline_site_asks_again_with_the_host_as_a_plain_word() -> None:
    backend = Searxng(zakon_engines())

    urls, _, warnings = await search(backend, f"site:{HOST} {WORDS}")

    assert backend.seen == {
        "yahoo": [f"site:{HOST} {WORDS}", f"{WORDS} {HOST}"],
        "naver": [f"site:{HOST} {WORDS}", f"{WORDS} {HOST}"],
        "yandex": [f"site:{HOST} {WORDS}", f"{WORDS} {HOST}"],
    }
    assert sorted(urls) == sorted(r["url"] for r in LAWS)  # the host's pages, nothing else
    assert any(f"site:{HOST} returned no matching page" in w for w in warnings), warnings
    assert any("plain word" in w for w in warnings)


async def test_the_explicit_site_option_gets_a_third_form_after_the_two_it_already_asks() -> None:
    backend = Searxng(zakon_engines())

    urls, _, _ = await search(
        backend, WORDS, SearchOptions(engines="yahoo,naver,yandex", site=HOST)
    )

    for engine in backend.seen:
        assert backend.seen[engine] == [f"site:{HOST} {WORDS}", WORDS, f"{WORDS} {HOST}"]
    assert sorted(urls) == sorted(r["url"] for r in LAWS)


async def test_look_alike_hosts_from_the_second_search_are_dropped() -> None:
    backend = Searxng({"naver": front_page_only})

    urls, _, _ = await search(backend, f"site:{HOST} {WORDS}")

    assert urls == [r["url"] for r in LAWS]
    assert not any("evil" in u or f"not{HOST}" in u for u in urls)


async def test_no_second_search_when_the_site_form_found_a_matching_page() -> None:
    backend = Searxng({"one": honours_site, "two": ignores_site})

    urls, _, warnings = await search(backend, f"site:{HOST} {WORDS}")

    assert backend.seen == {"one": [f"site:{HOST} {WORDS}"], "two": [f"site:{HOST} {WORDS}"]}
    assert urls == [r["url"] for r in LAWS]
    assert not any("plain word" in w for w in warnings)


async def test_a_front_page_that_shares_no_query_word_does_not_count_as_a_match() -> None:
    # Naver alone listed the host, with a page that shares no query word: not a result.
    backend = Searxng({"naver": front_page_only})

    await search(backend, f"site:{HOST} {WORDS}")

    assert len(backend.seen["naver"]) == 2


async def test_the_second_search_happens_once_and_an_empty_answer_stays_empty() -> None:
    backend = Searxng({"one": nothing_on_site, "two": nothing_on_site})

    urls, _, warnings = await search(backend, f"site:{HOST} {WORDS}")

    assert backend.seen == {
        "one": [f"site:{HOST} {WORDS}", f"{WORDS} {HOST}"],
        "two": [f"site:{HOST} {WORDS}", f"{WORDS} {HOST}"],
    }
    assert urls == []
    assert any(f"No page of {HOST} matched the query words" in w for w in warnings)
    assert not any("returned no matching page" in w for w in warnings)  # nothing was gained
    # The caller learns the second search was tried, so it does not try the same again.
    assert any(
        f"A second search naming {HOST} as a plain word was also tried" in w for w in warnings
    )


async def test_the_explicit_option_with_nothing_found_asks_exactly_three_forms() -> None:
    backend = Searxng({"one": nothing_on_site})

    urls, _, _ = await search(backend, WORDS, SearchOptions(engines="one", site=HOST))

    assert urls == []
    assert backend.seen["one"] == [f"site:{HOST} {WORDS}", WORDS, f"{WORDS} {HOST}"]


async def test_an_engine_that_refused_the_first_form_is_not_asked_again() -> None:
    backend = Searxng({"limited": nothing_on_site, "naver": front_page_only})

    urls, ok, _ = await search(backend, f"site:{HOST} {WORDS}")

    assert backend.seen["limited"] == [f"site:{HOST} {WORDS}"]
    assert len(backend.seen["naver"]) == 2
    assert urls == [r["url"] for r in LAWS]
    assert ok == ["naver"]


async def test_the_host_form_keeps_quoted_phrases_and_exclusions_and_drops_only_the_operator() -> (
    None
):
    backend = Searxng({"naver": front_page_only})
    query = f'"нічні рейси" site:{HOST} -site:other.example стаття {WORDS}'

    await search(backend, query)

    assert backend.seen["naver"] == [
        query,
        f'"нічні рейси" -site:other.example стаття {WORDS} {HOST}',
    ]


async def test_several_inline_hosts_are_all_named_in_the_second_search() -> None:
    backend = Searxng({"naver": front_page_only})

    await search(backend, f"site:{HOST} site:other.example {WORDS}")

    assert backend.seen["naver"][1] == f"{WORDS} {HOST} other.example"


async def test_a_host_named_only_inside_quotes_is_no_site_search_and_asks_once() -> None:
    backend = Searxng({"naver": nothing_on_site})

    await search(backend, f'"site:{HOST}" {WORDS}')

    assert backend.seen["naver"] == [f'"site:{HOST}" {WORDS}']


async def test_a_plain_search_without_a_site_is_unchanged() -> None:
    backend = Searxng({"naver": nothing_on_site})

    await search(backend, WORDS)

    assert backend.seen["naver"] == [WORDS]


async def test_the_time_window_travels_with_the_second_search() -> None:
    requests: list[httpx.Request] = []
    backend = Searxng({"naver": front_page_only})

    def transport(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/search":
            requests.append(request)
        return backend(request)

    client = SearxngClient(
        SearchSettings(min_interval_s=0), transport=httpx.MockTransport(transport)
    )
    try:
        await client.search(
            f"site:{HOST} {WORDS}", SearchOptions(engines="naver", time_range="year")
        )
    finally:
        await client.close()

    assert [r.url.params.get("time_range") for r in requests] == ["year", "year"]


async def test_engine_health_after_the_second_search_names_only_the_off_topic_engine() -> None:
    backend = Searxng(zakon_engines())
    client = SearxngClient(SearchSettings(min_interval_s=0), transport=httpx.MockTransport(backend))
    try:
        reply = await client.search(
            f"site:{HOST} {WORDS}", SearchOptions(engines="yahoo,naver,yandex")
        )
    finally:
        await client.close()

    # Yahoo's off-site pages share no word with the query: its health says so, as it always did.
    assert [(e.name, e.ok, e.reason) for e in reply.engines] == [
        ("yahoo", False, "off-topic for this query"),
        ("naver", True, None),
        ("yandex", True, None),
    ]
    assert "WARNING" not in render_search(reply)


def test_health_counts_every_extra_form_of_an_engine_not_only_the_last() -> None:
    def answered(*urls: str) -> EngineOutcome:
        rows = [{"url": u, "title": "t", "engines": ["one"]} for u in urls]
        return EngineOutcome("one", SearchPayload.model_validate({"results": rows}))

    failed = EngineOutcome("one", reason="HTTP 503")
    # The second form failed and the third answered: the engine is ok, but a form was missed.
    health, failures = form_health(
        (answered(),),
        (failed, answered(f"https://{HOST}/a")),
        frozenset(),
        uses_syntax=False,
        suggest_language=False,
    )
    assert failures == frozenset()
    assert health[0].ok and (health[0].reason or "").startswith(FORM_PARTIAL_PREFIX)

    health, failures = form_health(
        (failed,), (failed, failed), frozenset(), uses_syntax=False, suggest_language=False
    )
    assert failures == {"one"} and not health[0].ok


class SlowNaver:
    """The four packaged general engines; Naver is the one that lists the host's pages."""

    def __init__(self, naver_delay: float) -> None:
        self.naver_delay = naver_delay
        self.abandoned: list[str] = []

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/config":
            engines = [
                {"name": name, "categories": ["general"]}
                for name in ("duckduckgo web", "yandex", "yahoo", "naver")
            ]
            return httpx.Response(200, json={"engines": engines})
        engine, q = request.url.params["engines"], request.url.params["q"]
        if engine == "naver":
            try:
                await asyncio.sleep(self.naver_delay)
            except asyncio.CancelledError:
                self.abandoned.append(q)
                raise
        rows = front_page_only(q) if engine == "naver" else OFF_SITE
        return httpx.Response(
            200,
            json={
                "results": [{**r, "engines": [engine]} for r in rows],
                "unresponsive_engines": [],
            },
        )


async def test_the_second_search_waits_for_the_slow_engine_that_finds_the_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The plain-word form has no search syntax, so the packaged four-engine mix would cut
    # the wait once Yahoo, DuckDuckGo Web and Yandex had answered: before Naver, which is
    # the engine that lists the host's own pages.
    monkeypatch.setattr(backend_module, "_FAST_MAJORITY_MIN_S", 0.05)
    monkeypatch.setattr(backend_module, "_FAST_MAJORITY_GRACE_S", 0.05)
    monkeypatch.setattr(backend_module, "_FAST_FOUR_GRACE_S", 0.05)
    fake = SlowNaver(naver_delay=0.4)
    client = SearxngClient(
        SearchSettings(min_interval_s=0, straggler_wait_s=5), transport=httpx.MockTransport(fake)
    )
    try:
        await client.enabled_engines()
        began = time.monotonic()
        reply = await client.search(f"site:{HOST} {WORDS}", SearchOptions())
        took = time.monotonic() - began
    finally:
        await client.close()

    assert sorted(r.url for r in reply.results) == sorted(r["url"] for r in LAWS)
    assert fake.abandoned == []
    assert took < 3


async def test_an_offline_replay_answers_the_host_word_search_as_unavailable() -> None:
    # The panel replay serves only recorded forms and raises for any other: a capture made
    # before the second search existed must replay as it did, not fail.
    record = {
        "q": f"site:{HOST} {WORDS}",
        "options": {"engines": "one"},
        "requested": ["one"],
        "outcomes": [
            {
                "engine": "one",
                "payload": {"results": [{"url": "https://news.example/a", "title": "Новини"}]},
            }
        ],
    }
    backend = RecordedSearch([record])
    client = SearxngClient(SearchSettings(min_interval_s=0), backend=backend)
    try:
        reply = await client.search(f"site:{HOST} {WORDS}", SearchOptions(engines="one"))
    finally:
        await client.close()

    assert reply.results == () and backend.asked == [f"site:{HOST} {WORDS}"]


class Transport:
    """Answers `site:` forms with nothing and the host as a plain word as `plain` says."""

    def __init__(self, plain: dict[str, httpx.Response]) -> None:
        self.plain = plain
        self.seen: list[tuple[str, str]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        engine, q = request.url.params["engines"], request.url.params["q"]
        self.seen.append((engine, q))
        if "site:" in q:
            return httpx.Response(200, json={"results": []})
        return self.plain[engine]


def listed(engine: str) -> httpx.Response:
    row = {"url": f"https://{HOST}/laws/1", "title": "Розклад потягів", "engines": [engine]}
    return httpx.Response(200, json={"results": [row]})


async def retried(plain: dict[str, httpx.Response]) -> SearchResponse:
    transport = Transport(plain)
    client = SearxngClient(
        SearchSettings(min_interval_s=0), transport=httpx.MockTransport(transport)
    )
    try:
        return await client.search(
            f"site:{HOST} {WORDS}", SearchOptions(engines=",".join(plain), fallback=False)
        )
    finally:
        await client.close()


def second_search_note(reply: SearchResponse) -> str:
    return next(w for w in reply.warnings if "plain word" in w)


async def test_a_failed_host_word_search_is_reported_not_taken_for_an_empty_one() -> None:
    reply = await retried({"one": httpx.Response(503)})

    assert reply.results == () and reply.error is None
    health = reply.engines[0]
    assert health.reason == FORM_PARTIAL_PREFIX + "HTTPStatusError"
    note = second_search_note(reply)
    assert "failed (HTTPStatusError)" in note and "may have pages" in note
    assert "listed no matching page" not in note
    assert "one search form incomplete" in render_search(reply)


async def test_a_host_word_search_that_listed_nothing_is_still_reported_as_empty() -> None:
    reply = await retried({"one": httpx.Response(200, json={"results": []})})

    note = second_search_note(reply)
    assert "listed no matching page of the host either" in note
    assert FORM_PARTIAL_PREFIX not in (reply.engines[0].reason or "")


async def test_one_engine_failing_the_host_word_search_while_another_lists_nothing() -> None:
    reply = await retried({"one": httpx.Response(503), "two": httpx.Response(200, json={})})

    note = second_search_note(reply)
    assert "listed no matching page of the host either" in note
    assert "1 of 2 engines could not be asked" in note
    health = {e.name: e.reason or "" for e in reply.engines}
    assert FORM_PARTIAL_PREFIX in health["one"] and FORM_PARTIAL_PREFIX not in health["two"]


async def test_a_page_found_by_the_engine_that_answered_is_kept_when_another_failed() -> None:
    reply = await retried({"one": httpx.Response(503), "two": listed("two")})

    assert [r.url for r in reply.results] == [f"https://{HOST}/laws/1"]
    assert f"site:{HOST} returned no matching page from any engine" in reply.warnings[0]
    assert FORM_PARTIAL_PREFIX in (reply.engines[0].reason or "")


async def test_the_first_empty_answer_is_kept_when_every_engine_failed_the_second_search() -> None:
    reply = await retried({"one": httpx.Response(503), "two": httpx.Response(503)})

    assert reply.results == () and reply.error is None
    assert "failed (HTTPStatusError)" in second_search_note(reply)


QUOTE_PAIRS = ["“{}”", "«{}»", "„{}“", "「{}」", "『{}』", "‘{}’", '"{}"']  # noqa: RUF001


@pytest.mark.parametrize("pair", QUOTE_PAIRS)
def test_a_site_operator_inside_any_quoted_phrase_is_no_restriction(pair: str) -> None:
    query = "Cobalt " + pair.format("how site:example.org works")

    assert not site_filter(query).active
    assert host_form(query) == query
    assert "site" in site_content_words(query)  # the phrase's own words, operator included


@pytest.mark.parametrize("pair", QUOTE_PAIRS)
def test_an_operator_outside_the_phrase_is_still_a_restriction_and_the_phrase_is_kept(
    pair: str,
) -> None:
    phrase = pair.format("how site:example.com works")
    query = f"site:{HOST} {phrase} guide"

    assert site_filter(query).hosts == (HOST,)
    assert host_form(query) == f"{phrase} guide {HOST}"
    assert "site" in site_content_words(query) and HOST not in site_content_words(query)


async def test_a_literal_site_operator_in_curly_quotes_is_searched_once_and_kept() -> None:
    query = "Cobalt “how site:example.org works”"
    seen: list[str] = []

    def transport(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.params["q"])
        row = {
            "url": "https://manual.test/syntax",
            "title": "Cobalt syntax guide",
            "content": "Cobalt how site:example.org works",
        }
        return httpx.Response(200, json={"results": [row]})

    client = SearxngClient(
        SearchSettings(min_interval_s=0), transport=httpx.MockTransport(transport)
    )
    try:
        reply = await client.search(query, SearchOptions(engines="one", fallback=False))
    finally:
        await client.close()

    assert seen == [query]
    assert [r.url for r in reply.results] == ["https://manual.test/syntax"]
    assert not any("quoted phrase" in w for w in reply.warnings), reply.warnings
