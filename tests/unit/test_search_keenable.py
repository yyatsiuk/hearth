"""Keenable is asked first and alone; the other engines are its fallback.

Every transport here is fake: no test sends a request to Keenable.
"""

import asyncio
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from hearth.cache.store import SQLiteCache
from hearth.config import SearchSettings, Settings, hearth_home
from hearth.models import SearchOptions, SearchResponse
from hearth.policy.gate import PolicyGate
from hearth.search import primary
from hearth.search.batch_output import render_batch_search
from hearth.search.client import SearxngClient
from hearth.search.fusion import EngineList
from hearth.search.order_so_far import OrderSoFar
from hearth.search.output import render_search, render_search_json
from hearth.search.parsing import field_filters
from hearth.search.previews import clean, cut, cut_previews
from hearth.setup.doctor import _search_order
from hearth.setup.files import search_settings_content

FOUR = ("yahoo", "duckduckgo web", "yandex", "naver")
FIVE = ("keenable", *FOUR)
QUERY = "python asyncio guide"
ROWS = [
    {"url": f"https://example.net/{n}", "title": f"python asyncio guide {n}", "snippet": "text"}
    for n in (3, 1, 2)
]


@pytest.fixture(autouse=True)
def keenable_on(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.delenv("_HEARTH_NO_KEENABLE")
    monkeypatch.delenv("KEENABLE_API_KEY", raising=False)
    yield


class Fake:
    """Keenable and SearXNG, each keeping what it was sent."""

    def __init__(self, **reply: Any) -> None:
        self.sent: list[httpx.Request] = []
        self.asked: list[str] = []
        self.inventory = 0
        self.status: int = reply.get("status", 200)
        self.headers: dict[str, str] = reply.get("headers", {})
        self.body: Any = reply.get("body", {"results": ROWS})
        self.delay: float = reply.get("delay", 0.0)
        self.down = False

    async def keenable(self, request: httpx.Request) -> httpx.Response:
        self.sent.append(request)
        await asyncio.sleep(self.delay)
        return httpx.Response(self.status, headers=self.headers, json=self.body)

    async def searxng(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("not running", request=request)
        if request.url.path == "/config":
            self.inventory += 1
            engines = [{"name": n, "categories": ["general", "news"]} for n in FOUR]
            return httpx.Response(200, json={"engines": engines})
        engine = request.url.params["engines"]
        self.asked.append(engine)
        row = {"url": f"https://example.org/{engine[:3]}", "engines": [engine], "title": QUERY}
        return httpx.Response(200, json={"results": [row]})


def client(fake: Fake, *, cache: SQLiteCache | None = None, **settings: Any) -> SearxngClient:
    clock = settings.pop("clock", None)
    extra = {"clock": clock} if clock else {}
    return SearxngClient(
        SearchSettings(min_interval_s=0, **settings),
        cache=cache,
        transport=httpx.MockTransport(fake.searxng),
        keenable_transport=httpx.MockTransport(fake.keenable),
        **extra,
    )


async def run(fake: Fake, query: str = QUERY, **options: Any) -> SearchResponse:
    search = client(fake)
    try:
        return await search.search(query, SearchOptions(**options))
    finally:
        await search.close()


def names(response: SearchResponse) -> list[str]:
    return [e.name for e in response.engines]


async def test_a_normal_search_asks_keenable_alone_and_keeps_its_order() -> None:
    fake = Fake()
    fake.down = True  # SearXNG is not running: nothing asks it.
    found = await run(fake, '"asyncio guide" python')
    (request,) = fake.sent
    assert str(request.url) == "https://api.keenable.ai/v1/search/public"
    assert request.headers["X-Keenable-Title"] == "hearth"
    assert "X-API-Key" not in request.headers
    assert json.loads(request.content) == {
        "query": '"asyncio guide" python',
        "max_results": 10,
        "snippet_max_length": 3000,
    }
    assert [r.url for r in found.results] == [row["url"] for row in ROWS]
    assert names(found) == ["keenable"] and not found.warnings and not found.failed


@pytest.mark.parametrize(
    ("reply", "why"),
    [
        ({"status": 500}, "HTTP 500"),
        ({"status": 429}, "rate limit (HTTP 429)"),
        ({"body": {"unexpected": 1}}, "ValidationError"),
        ({"body": {"results": ROWS[:2]}}, "fewer than 3 usable results"),
        ({"body": {"results": [ROWS[0]] * 5}}, "fewer than 3 usable results"),
        (
            {"body": {"results": [r | {"title": "other", "url": r["url"]} for r in ROWS]}},
            "half of the question's topic words",
        ),
    ],
)
async def test_the_others_are_asked_when_keenable_falls_short(
    reply: dict[str, Any], why: str
) -> None:
    fake = Fake(**reply)
    found = await run(fake)
    assert sorted(fake.asked) == sorted(FOUR)
    assert names(found) == list(FIVE) and not found.failed
    assert why in found.warnings[0] and "the other engines were asked" in found.warnings[0]
    assert {f"https://example.org/{e[:3]}" for e in FOUR} <= {r.url for r in found.results}


async def test_a_slow_keenable_starts_the_others_and_is_still_waited_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(primary, "HEDGE_S", 0.05)
    fake = Fake(delay=0.2)
    found = await run(fake)
    assert sorted(fake.asked) == sorted(FOUR)
    assert len(found.results) == len(ROWS) + len(FOUR)
    assert "had not answered" in found.warnings[0]


async def test_a_silent_keenable_is_given_up_like_any_straggler(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(primary, "HEDGE_S", 0.05)
    fake = Fake(delay=30)
    search = client(fake, straggler_wait_s=0.3)
    try:
        began = asyncio.get_running_loop().time()
        found = await search.search(QUERY)
    finally:
        await search.close()
    assert asyncio.get_running_loop().time() - began < 1.0
    assert names(found) == list(FIVE) and "slow" in (found.engines[0].reason or "")


async def test_a_rate_limit_rests_keenable_for_as_long_as_it_says() -> None:
    fake = Fake(status=429, headers={"Retry-After": "7200"})
    now = [0.0]
    search = client(fake, clock=lambda: now[0])
    try:
        await search.search(QUERY)
        now[0] = 7199.0
        rested = await search.search("second python guide")
        assert len(fake.sent) == 1 and "resting" in rested.warnings[0]
        now[0] = 7201.0
        await search.search("third python guide")
        assert len(fake.sent) == 2
    finally:
        await search.close()


async def test_a_spent_monthly_budget_rests_for_hours_then_probes_once() -> None:
    fake = Fake(status=429, body={"code": "keyless_monthly_budget_exhausted"})
    now = [0.0]
    search = client(fake, clock=lambda: now[0])
    try:
        await search.search(QUERY)
        now[0] = 5 * 3600.0
        await search.search("second python guide")
        assert len(fake.sent) == 1
        now[0], fake.delay = 7 * 3600.0, 0.05
        await asyncio.gather(search.search("third guide"), search.search("fourth guide"))
        assert len(fake.sent) == 2
    finally:
        await search.close()


async def test_site_exclusion_and_date_use_keenables_own_fields() -> None:
    fake = Fake()
    await run(fake, "python guide -site:pinterest.com", site="example.net", time_range="week")
    body = json.loads(fake.sent[0].content)
    assert body["query"] == "python guide"
    assert body["site"] == "example.net"
    assert body["exclude_domains"] == ["pinterest.com"]
    assert body["published_after"] == "7d"
    assert field_filters("a site:x.org") == ("a", "x.org", ())
    assert field_filters("a site:x.org site:y.org") == ("a site:x.org site:y.org", None, ())
    assert field_filters("site:x.org") == ("site:x.org", None, ())


async def test_off_site_rows_are_not_kept_and_send_the_search_to_the_others() -> None:
    fake = Fake()
    found = await run(fake, site="example.org")
    assert fake.asked and all("example.org" in r.url for r in found.results)


async def test_named_engines_and_other_categories_keep_todays_route() -> None:
    fake = Fake()
    named = await run(fake, engines="yandex")
    news = await run(fake, categories="news")
    assert not fake.sent and names(named) == ["yandex"] and names(news) == list(FOUR)
    only = await run(fake, engines="keenable")
    assert names(only) == ["keenable"] and len(fake.sent) == 1
    assert sorted(fake.asked) == sorted(("yandex", *FOUR))  # keenable alone asked no other


async def test_disabled_engines_turns_it_off_and_nothing_else_changes(tmp_path: Path) -> None:
    fake = Fake()
    search = client(fake, disabled_engines=("keenable",))
    try:
        assert await search.enabled_engines() == FOUR
        found = await search.search(QUERY)
        await search.search(QUERY, SearchOptions(engines="keenable,yandex"))
    finally:
        await search.close()
    assert not fake.sent and names(found) == list(FOUR)
    assert not found.disabled_engines and not found.warnings
    assert search_settings_content(("keenable",)) == search_settings_content(())


async def test_turning_it_off_takes_effect_and_serves_no_keenable_listing(tmp_path: Path) -> None:
    config = hearth_home() / "config.toml"
    config.write_text("[search]\nmin_interval_s = 0\n", encoding="utf-8")
    fake = Fake()
    search = SearxngClient(
        gate=PolicyGate(Settings()),
        cache=SQLiteCache(tmp_path / "cache.db"),
        transport=httpx.MockTransport(fake.searxng),
        keenable_transport=httpx.MockTransport(fake.keenable),
    )
    try:
        assert names(await search.search(QUERY)) == ["keenable"]
        assert (await search.search(QUERY)).cached
        config.write_text(
            '[search]\nmin_interval_s = 0\ndisabled_engines = ["keenable"]\n', encoding="utf-8"
        )
        off = await search.search(QUERY)
    finally:
        await search.close()
    assert not off.cached and names(off) == list(FOUR) and len(fake.sent) == 1


async def test_a_fallback_answer_is_not_cached(tmp_path: Path) -> None:
    fake = Fake(status=500)
    search = client(fake, cache=SQLiteCache(tmp_path / "cache.db"))
    try:
        await search.search(QUERY)
        fake.status = 200
        again = await search.search(QUERY)
    finally:
        await search.close()
    assert not again.cached and names(again) == ["keenable"]


async def test_keenable_rows_stand_when_searxng_is_not_running() -> None:
    fake = Fake(body={"results": ROWS[:2]})
    fake.down = True
    found = await run(fake)
    assert not found.failed and [r.url for r in found.results] == [r["url"] for r in ROWS[:2]]
    assert "could not be asked" in found.warnings[0]


@pytest.mark.parametrize("status", [200, 500])
async def test_reading_ahead_hooks_fire(status: int) -> None:
    fake = Fake(status=status)
    heard: list[tuple[EngineList, ...]] = []
    orders: list[OrderSoFar] = []
    search = client(fake)
    try:
        await search.search(QUERY, on_answer=heard.append, on_order=orders.append)
    finally:
        await search.close()
    assert heard and (status != 200 or orders[0].urls[0] == ROWS[0]["url"])


async def test_batch_and_comparison_searches_take_the_same_path() -> None:
    fake = Fake()
    search = client(fake)
    try:
        await search.batch_search((QUERY, "python guide"))
        await search.search("Compare Rust, Go and Zig memory safety")
    finally:
        await search.close()
    assert len(fake.sent) >= 3


async def test_the_key_comes_from_the_environment_and_stays_out_of_reply_and_log(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("DEBUG")
    monkeypatch.setenv("KEENABLE_API_KEY", "keen_secret123")
    fake = Fake(status=401)
    found = await run(fake)
    assert str(fake.sent[0].url) == "https://api.keenable.ai/v1/search"
    assert fake.sent[0].headers["X-API-Key"] == "keen_secret123"
    assert "keen_secret123" not in found.model_dump_json() + caplog.text
    monkeypatch.setenv("KEENABLE_API_KEY", "two words")
    unusable = await run(Fake())
    assert "two words" not in unusable.model_dump_json()


def long_rows(count: int = 10) -> list[dict[str, str]]:
    text = "The python asyncio guide explains tasks and queues in detail. " * 60
    return [
        {"url": f"https://example.net/{n}", "title": f"python asyncio guide {n}", "snippet": text}
        for n in range(count)
    ]


async def test_first_three_previews_are_long_the_rest_short_and_the_cut_is_marked() -> None:
    found = await run(Fake(body={"results": long_rows()}))
    lengths = [len(r.snippet) for r in found.results]
    assert all(1300 < n <= 2000 for n in lengths[:3]), lengths
    assert all(250 < n <= 400 for n in lengths[3:]), lengths
    for result in found.results:
        assert result.snippet.endswith("in detail. … (truncated)")
    reply = render_search(found)
    assert found.results[0].snippet in reply and 8000 < len(reply) <= 11_000
    assert (
        found.results[0].snippet in json.loads(render_search_json(found))["results"][0]["snippet"]
    )


@pytest.mark.parametrize("queries", [1, 10])
async def test_a_batch_keeps_its_limit_and_gives_the_first_preview_the_most(queries: int) -> None:
    search = client(Fake(body={"results": long_rows()}))
    try:
        replies = await search.batch_search(tuple(f"{QUERY} {n}" for n in range(queries)))
    finally:
        await search.close()
    reply = render_batch_search(replies)
    assert len(reply) <= 18_000
    for section in reply.split("Search: ")[1:]:
        quotes = [len(line) for line in section.splitlines() if "asyncio guide explains" in line]
        assert quotes[0] == max(quotes) and quotes[0] > 600, quotes


def test_preview_text_is_cleaned_and_cut_at_a_word() -> None:
    raw = "# Head\n<p>A **bold** [link](https://x.org/a_(b)) ![i](p.png) &amp; Vec<T>\x07\u202e</p>"
    assert clean(raw) == "Head A bold link & Vec<T>"
    assert cut("alpha beta gamma delta epsilon", 23) == "alpha … (truncated)"
    assert cut("short", 24) == "short"


async def test_other_engines_previews_stay_as_they_were() -> None:
    fake = Fake()
    search = client(fake, disabled_engines=("keenable",))
    try:
        found = await search.search(QUERY)
    finally:
        await search.close()
    assert cut_previews(found) == found


def test_doctor_names_keenable_first_and_keeps_the_learned_order_behind_it() -> None:
    assert _search_order(FIVE).detail.startswith("Keenable first")
    assert "Learned order" in _search_order(FIVE).detail
    assert _search_order(FOUR).detail.startswith("Learned order")


@pytest.mark.parametrize("code", ["2**3 and 4**5", "src/**/*.py", "f(*args, **options)", "a ** b"])
def test_a_preview_keeps_the_double_star_of_code(code: str) -> None:
    assert clean(code) == code
