"""Ordering a search again after each engine's answer (docs/DESIGN.md section 10, Asked ahead)."""

import asyncio
from collections import Counter
from itertools import groupby

import pytest

from hearth.models import SearchOptions, SearchResponse
from hearth.reply_memo import one_reply
from hearth.search import features, fusion, parsing, result_copies, topic
from hearth.search.features import listing_features, query_terms, tokenizer, url_words
from hearth.search.forms import EngineOutcome
from hearth.search.fusion import EngineList
from hearth.search.listing import Listing
from hearth.search.order_so_far import order_so_far
from hearth.search.parsing import RawResult, SearchPayload
from hearth.text.words import fold

ENGINES = ("yahoo", "duckduckgo web", "yandex", "naver")
QUERY = 'how long is the "river bridge" at Lunden in October 2026'
PLACES = ("lunden", "harbour", "мост", "橋の長さ", "Brücke")


def answer(engine: int) -> tuple[RawResult, ...]:
    """Eight pages, most of them listed by the other engines too, in another order."""
    return tuple(
        RawResult(
            title=f"The River-Bridge, {PLACES[n % 5]} {n}",
            url=f"https://www.site{n}.example/{PLACES[n % 5]}/river-bridge?utm_source=x",
            content=f"Oct {n + 1}, 2026 · The river bridge at Lunden is {n * 90} metres long.",
        )
        for n in ((place * (2 * engine + 1)) % 11 for place in range(8))
    )


def orders() -> list[SearchResponse]:
    """The order after each engine's answer."""

    async def run() -> list[SearchResponse]:
        listing, found = Listing(None), []
        rows = [SearchPayload(results=answer(n)) for n in range(len(ENGINES))]
        for count in range(1, len(ENGINES) + 1):
            outcomes = tuple(
                EngineOutcome(engine, rows[n] if n < count else None)
                for n, engine in enumerate(ENGINES)
            )
            found.append(await listing.fuse(QUERY, QUERY, SearchOptions(), ENGINES, outcomes))
        return found

    return asyncio.run(run())


def test_the_order_is_the_same_with_and_without_what_was_kept() -> None:
    plain = orders()
    with one_reply():
        assert orders() == plain
    assert len(plain[-1].results) >= 8


def test_a_result_is_taken_apart_once_however_often_it_is_ordered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    work: Counter[str] = Counter()

    def count(module: object, name: str) -> None:
        function = getattr(module, name)

        def counted(*args: object, **kwargs: object) -> object:
            work[f"{name} {args}"] += 1
            return function(*args, **kwargs)

        monkeypatch.setattr(module, name, counted)

    count(features, "_site_features")
    count(fusion, "normalize_url")
    count(fusion, "without_index_dateline")
    count(parsing, "_fold_phrase")
    count(topic, "_address_words")
    with one_reply():
        for response in orders():
            lists = [EngineList("yahoo", answer(0)), EngineList("yandex", answer(2))]
            order = order_so_far(QUERY, response.results, lists)
            assert order.likely(order.urls)
        once = work.copy()
        orders()
        assert work == once  # the same listings again: nothing is left to work out
    named = {name.split()[0] for name in work}
    assert named == {
        "_site_features",
        "normalize_url",
        "without_index_dateline",
        "_fold_phrase",
        "_address_words",
    }
    # A phrase is folded for the text it stands in, once a text; the rest once a result.
    repeated = {name: times for name, times in work.items() if times > 1}
    assert all(name.startswith("_fold_phrase") for name in repeated), repeated


def test_a_listings_words_are_those_of_its_title_address_and_snippet_read_as_one() -> None:
    for query in ("river bridge", "мост длина", "橋 長さ"):
        read = tokenizer(query)
        for raw in answer(0):
            whole = Counter(read(f"{raw.title} {url_words(raw.url)} {raw.content}"))
            listed = features._listed(query, raw.title, raw.content, raw.url)
            assert listed.length == whole.total()
            assert listed.counts == {t: whole[t] for t in query_terms(query) if t in whole}


def test_a_row_still_counts_its_neighbours() -> None:
    rows = fusion.fuse([EngineList("yahoo", answer(0)), EngineList("yandex", answer(1))])
    with one_reply():
        alone = listing_features(QUERY, rows[:1], ENGINES, frozenset())
        beside = listing_features(QUERY, rows, ENGINES, frozenset())
    assert alone[0]["lex:bm25"] != beside[0]["lex:bm25"]
    assert beside == listing_features(QUERY, rows, ENGINES, frozenset())


def folded_letter_by_letter(text: str) -> str:
    text, parts, end = fold(text), [], 0
    for separator, run in groupby(text, parsing._separator):
        part = "".join(run)
        start, end = end, end + len(part)
        parts.append(" " if separator and start and end < len(text) else part)
    return " ".join("".join(parts).split())


@pytest.mark.parametrize(
    "text",
    [
        "",
        "  ",
        "...",
        "New.  York",
        "--New--York--",
        "C#",
        "a-b (c) d!",
        "«Мост» — 橋。長さ",
        "x..x",
    ],
)
def test_a_phrase_folds_as_it_did_letter_by_letter(text: str) -> None:
    assert parsing._fold_phrase(text) == folded_letter_by_letter(text)


def test_an_address_is_compared_with_the_others_without_reading_it_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The reads of one call compare all their addresses each time one of them moves on.
    asked: list[str] = []
    monkeypatch.setattr(result_copies, "normalize_url", lambda url: asked.append(url) or url)
    with one_reply():
        for _ in range(3):
            assert result_copies.request_key("https://a.example/x#part").endswith("/x#part#part")
    assert len(asked) == 1
