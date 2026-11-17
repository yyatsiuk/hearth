"""What the ranker is told about each result: listing evidence and page evidence."""

import math

import pytest

from hearth.models import SearchResult
from hearth.search.features import (
    PAGE_FEATURES,
    PageText,
    listing_features,
    page_features,
    tokens,
)
from hearth.search.fusion import FusedResult

ENGINES = ("yahoo", "duckduckgo web", "swisscows", "yandex", "naver")


def fused(url: str, ranks: dict[str, int], title: str = "", snippet: str = "") -> FusedResult:
    result = SearchResult(title=title, url=url, snippet=snippet, engines=tuple(sorted(ranks)))
    return FusedResult(result=result, ranks=tuple(ranks.items()))


def test_engine_evidence_keeps_each_engine_apart_and_counts_the_bing_family_once() -> None:
    results = [
        fused("https://docs.example.org/a", {"yahoo": 1, "duckduckgo web": 2, "yandex": 4}),
        fused("https://example.com/b", {"naver": 1}),
    ]

    first, second = listing_features("query words", results, ENGINES, frozenset({"swisscows"}))

    assert first["rr:yahoo"] == 1.0 and first["rr:duckduckgo web"] == 0.5
    assert first["rr:yandex"] == 0.25 and first["rr:swisscows"] == 0.0 == first["rr:naver"]
    assert (first["n_engines"], first["n_bing"], first["n_other"]) == (3.0, 2.0, 1.0)
    # The old formula: engines that agree, times how high they placed the page.
    assert first["current"] == pytest.approx(3 * (1 + 0.5 + 0.25))
    assert first["best_rr"] == 1.0 and first["today_rr"] == 1.0 and second["today_rr"] == 0.5
    # A failed engine is known as failed and does not count against agreement.
    assert first["fail:swisscows"] == 1.0 and first["fail:yahoo"] == 0.0
    assert first["share"] == pytest.approx(3 / 4) and first["q:alive"] == 4.0
    assert second["rr:naver"] == 1.0 and second["n_bing"] == 0.0 and second["q:pool"] == 2.0


def test_listing_text_is_matched_per_field_and_stop_words_do_not_count() -> None:
    results = [
        fused(
            "https://github.com/acme/retry-budget",
            {"yahoo": 1},
            title="How to use a retry budget",
            snippet="The budget caps retries; see the gRPC notes.",
        ),
        fused("https://gist.github.com/x/1", {"yandex": 1}, title="unrelated"),
    ]

    row, other = listing_features(
        'how to use "retry budget" in grpc', results, ENGINES, frozenset()
    )

    # "how", "to", "use" and "in" are stop words: three terms remain.
    assert row["q:tokens"] == 3.0 and row["q:question"] == 1.0 and row["q:syntax"] == 1.0
    assert row["lex:title"] == pytest.approx(2 / 3)  # retry, budget
    assert row["lex:snippet"] == pytest.approx(2 / 3)  # budget, grpc ("retries" is another word)
    assert row["lex:url"] == pytest.approx(2 / 3)
    assert row["lex:cover"] == 1.0
    assert row["lex:phrase"] == 1.0 and row["lex:has_phrase"] == 1.0
    assert row["lex:bm25"] > other["lex:bm25"] == 0.0
    assert other["lex:phrase"] == 0.0


def test_site_evidence_reads_the_host_not_a_substring_of_it() -> None:
    urls = [
        "https://gist.github.com/x/1",
        "https://notgithub.com/x",
        "https://docs.python.org/3/library/asyncio.html",
        "https://www.asyncio-guide.dev/",
        "https://example.edu/paper.pdf?download=1",
    ]
    rows = listing_features("asyncio", [fused(u, {"yahoo": i}) for i, u in enumerate(urls, 1)],
                            ENGINES, frozenset())  # fmt: skip

    assert [r["host:code"] for r in rows] == [1.0, 0.0, 0.0, 0.0, 0.0]
    assert rows[2]["host:docs"] == 1.0 and rows[2]["host:public"] == 1.0
    assert rows[2]["host:depth"] == 3.0 and rows[3]["host:root"] == 1.0
    # The query word is the site's own name.
    assert rows[3]["host:in_query"] == 1.0 and rows[0]["host:in_query"] == 0.0
    assert rows[4]["host:pdf"] == 1.0 and rows[4]["url:query"] == 1.0


def test_tokens_keep_the_names_programmers_search_for() -> None:
    assert tokens("C++ vs Node.js: the std::move of asyncio_run, v2.1. A budget.") == [
        "c++", "node.js", "std", "move", "asyncio_run", "v2.1", "budget",
    ]  # fmt: skip


def page(text: str, title: str = "") -> PageText:
    return PageText(readable=True, title=title, text=text, words=len(text.split()))


def test_page_evidence_is_missing_for_an_unread_page_and_zero_for_an_unreadable_one() -> None:
    results = [fused(f"https://example.com/{i}", {"yahoo": i}) for i in (1, 2, 3)]

    unread, dead, live = page_features(
        "retry budget", results, [None, PageText(readable=False), page("A retry budget.")]
    )

    assert set(unread) == set(PAGE_FEATURES) and all(math.isnan(v) for v in unread.values())
    assert dead == dict.fromkeys(PAGE_FEATURES, 0.0)
    assert live["pl:ok"] == 1.0 and live["pl:cover"] == 1.0


def test_page_text_is_matched_whole_at_its_start_and_in_its_best_passage() -> None:
    filler = "lorem ipsum dolor sit amet " * 80  # 2,160 characters without a query word
    text = f"Intro about budget.\n{filler}\nThe retry budget for gRPC is 20%.\n```\nx\n```"
    results = [fused("https://example.com/a", {"yahoo": 1}, title="retry budget grpc")]

    (row,) = page_features('"retry budget" grpc', results, [page(text, title="Retry notes")])

    assert row["pl:cover"] == 1.0
    assert row["pl:cover_head"] == pytest.approx(1 / 3)  # only "budget" is in the first 1,500
    assert row["pl:window"] == 1.0  # one passage holds all three words
    assert row["pl:phrase"] == 1.0 and row["pl:title"] == pytest.approx(1 / 3)
    assert row["pl:code"] == 1.0 and row["pl:bm25"] > 0
    assert row["pl:words"] == pytest.approx(math.log10(len(text.split()) + 1))


def test_one_pages_evidence_does_not_depend_on_which_other_pages_were_read() -> None:
    results = [
        fused(f"https://example.com/{i}", {"yahoo": i}, title="retry budget") for i in (1, 2)
    ]
    first = page("retry budget retry budget and more words")
    other = page("budget " * 500)

    alone = page_features("retry budget", results, [first, None])[0]
    together = page_features("retry budget", results, [first, other])[0]

    assert alone == together
