from typing import Any

from hearth.search.fusion import EngineList, fuse
from hearth.search.parsing import (
    PLAIN_WORDS_ENGINE,
    RawResult,
    engine_queries,
    has_search_syntax,
    on_site,
    plain_words,
    site_filter,
)


def listing(engine: str, *results: dict[str, Any]) -> EngineList:
    return EngineList(engine, tuple(RawResult.model_validate(r) for r in results))


def test_one_page_from_two_engines_is_one_result_with_both_ranks() -> None:
    fused = fuse(
        (
            listing("a", {"url": "https://example.com/1"}, {"url": "https://example.com/2"}),
            listing("b", {"url": "https://example.com/2"}),
        ),
        limit=10,
    )

    assert [f.result.url for f in fused] == ["https://example.com/2", "https://example.com/1"]
    assert fused[0].ranks == (("a", 2), ("b", 1))
    assert fused[0].result.engines == ("a", "b")
    # len(ranks) * sum(1 / rank): 2 * (1/2 + 1/1)
    assert fused[0].result.score == 3.0
    assert fused[1].ranks == (("a", 1),) and fused[1].result.score == 1.0


def test_ties_break_on_best_rank_then_requested_engine_order_then_url() -> None:
    fused = fuse(
        (
            listing("b", {"url": "https://b.example/only"}),
            listing("a", {"url": "https://a.example/only"}),
        ),
        limit=10,
    )
    # Equal scores and best ranks: b was requested first.
    assert [f.result.url for f in fused] == ["https://b.example/only", "https://a.example/only"]

    fused = fuse(
        (
            listing("a", *({"url": f"https://example.com/{i}"} for i in (1, 2, 3))),
            listing("b", *({"url": f"https://example.com/{i}"} for i in (7, 8, 9, 10, 11, 3))),
        ),
        limit=10,
    )
    # Page 3 (ranks 3 and 6) scores 2 * (1/3 + 1/6) = 1 exactly, like pages 1 and 7.
    assert [(f.result.url, f.result.score) for f in fused][:3] == [
        ("https://example.com/1", 1.0),  # best rank 1, engine a
        ("https://example.com/7", 1.0),  # best rank 1, engine b
        ("https://example.com/3", 1.0),  # best rank 3
    ]

    fused = fuse(
        (
            listing("a", {"url": "https://example.com/y"}, {"url": "https://example.com/x"}),
            listing("b", {"url": "https://example.com/x"}, {"url": "https://example.com/y"}),
        ),
        limit=10,
    )
    # Same score, same best rank, same earliest engine: the URL decides.
    assert [f.result.url for f in fused] == ["https://example.com/x", "https://example.com/y"]


def test_an_engine_listing_a_page_twice_counts_once_at_its_best_rank() -> None:
    fused = fuse(
        (
            listing(
                "a",
                {"url": "https://example.com/x?utm_source=feed"},
                {"url": "https://EXAMPLE.com/x"},
                {"url": "https://example.com/y"},
            ),
            listing("b", {"url": "https://example.com/y"}),
        ),
        limit=10,
    )

    ranks = {f.result.url: f.ranks for f in fused}
    assert ranks == {
        "https://example.com/x": (("a", 1),),
        "https://example.com/y": (("a", 2), ("b", 1)),
    }


def test_engine_order_comes_from_searxng_positions() -> None:
    # SearXNG reorders one engine's list when a duplicate merges; positions keep the original.
    fused = fuse(
        (
            listing(
                "a",
                {"url": "https://example.com/third", "positions": [3, 4]},
                {"url": "https://example.com/first", "positions": [1]},
                {"url": "https://example.com/second", "positions": [2]},
            ),
        ),
        limit=10,
    )
    assert [(f.result.url, f.ranks) for f in fused] == [
        ("https://example.com/first", (("a", 1),)),
        ("https://example.com/second", (("a", 2),)),
        ("https://example.com/third", (("a", 3),)),
    ]


def test_results_another_engine_answered_are_not_attributed_to_the_requested_one() -> None:
    # SearXNG answers an engine name it does not know with its default engines.
    fused = fuse(
        (
            listing(
                "a",
                {"url": "https://example.com/mine", "engines": ["a"]},
                {"url": "https://example.com/theirs", "engines": ["yahoo"]},
            ),
        ),
        limit=10,
    )
    assert [f.result.url for f in fused] == ["https://example.com/mine"]


def test_site_filter_and_invalid_urls() -> None:
    fused = fuse(
        (
            listing(
                "a",
                {"url": "https://other.org/kubernetes"},
                {"url": "javascript:bad()"},
                {"url": "https://docs.example.com/guide"},
                {"url": "https://notexample.com/page"},
                {"url": "https://example.com/start"},
            ),
        ),
        limit=10,
        site="example.com",
    )
    assert sorted(f.result.url for f in fused) == [
        "https://docs.example.com/guide",
        "https://example.com/start",
    ]


def test_merged_fields_longer_snippet_filled_title_first_date_and_limit() -> None:
    fused = fuse(
        (
            listing(
                "a",
                {"url": "https://example.com/p", "content": "short"},
                {"url": "https://example.com/q"},
            ),
            listing(
                "b",
                {
                    "url": "https://example.com/p",
                    "title": "Title from b",
                    "content": "4 days ago · a much longer snippet",
                    "publishedDate": "2026-11-01",
                },
            ),
            listing(
                "c",
                {"url": "https://example.com/p", "title": "Title from c", "publishedDate": "2020"},
            ),
        ),
        limit=1,
    )

    assert len(fused) == 1
    result = fused[0].result
    assert result.title == "Title from b"
    assert result.snippet == "a much longer snippet"
    assert result.published == "2026-11-01"
    assert result.engines == ("a", "b", "c")


def test_engine_crawl_age_is_not_part_of_a_snippet() -> None:
    # DuckDuckGo opened a 2023 paper's snippet with "4 days ago ·": when the engine last
    # saw the page, which reads as the page's date and goes stale in the search cache.
    fused = fuse(
        (
            listing(
                "a",
                {"url": "https://example.org/a", "content": "4 days ago · In total, the set"},
                {"url": "https://example.org/b", "content": "1 hour ago - Breaking news text"},
                {"url": "https://example.org/c", "content": "Sep 1, 2023 · A dated abstract"},
                {"url": "https://example.org/d", "content": "3 days ago we shipped a release"},
            ),
        ),
        limit=10,
    )

    assert {f.result.url: f.result.snippet for f in fused} == {
        "https://example.org/a": "In total, the set",
        "https://example.org/b": "Breaking news text",
        # An absolute date is the engine's claim about the page; it is passed on as given.
        "https://example.org/c": "Sep 1, 2023 · A dated abstract",
        # Without the separator the words are the page's own sentence.
        "https://example.org/d": "3 days ago we shipped a release",
    }


def test_plain_words_drop_quotes_colons_and_operator_keywords() -> None:
    assert (
        plain_words('"RuntimeError: CUDA out of memory" site:github.com fix')
        == "RuntimeError CUDA out of memory github.com fix"
    )
    assert plain_words("intitle:redis INURL:docs filetype:pdf ext:md x") == "redis docs pdf md x"
    assert plain_words('"deadlock detected" postgres ShareLock') == (
        "deadlock detected postgres ShareLock"
    )


def test_search_syntax_is_a_quote_or_a_word_followed_by_a_colon() -> None:
    assert has_search_syntax('"exact phrase" here')
    assert has_search_syntax("site:github.com tokio")
    assert has_search_syntax("RuntimeError: CUDA out of memory")
    assert not has_search_syntax("postgres advisory locks explained")
    assert has_search_syntax("c++ std::vector")
    assert not has_search_syntax("c++ vector : spacing")


def test_only_duckduckgo_gets_the_plain_words() -> None:
    engines = ("yahoo", PLAIN_WORDS_ENGINE, "yandex")
    assert engine_queries("plain words", engines) == dict.fromkeys(engines, "plain words")
    assert engine_queries('site:github.com "a b"', engines) == {
        "yahoo": 'site:github.com "a b"',
        PLAIN_WORDS_ENGINE: "github.com a b",
        "yandex": 'site:github.com "a b"',
    }


def test_site_filter_matches_host_and_subdomain_and_rejects_lookalikes() -> None:
    scoped = site_filter("Canada Budget 2024 full report pdf site:budget.canada.ca")
    assert scoped.active and scoped.hosts == ("budget.canada.ca",)
    assert scoped.allows("https://budget.canada.ca/2024/report-rapport/budget-2024.pdf")
    assert scoped.allows("https://www.budget.canada.ca/2024/report-rapport/budget-2024.pdf")
    assert scoped.allows("https://archive.budget.canada.ca/2024/summary.html")
    assert not scoped.allows("https://www.nbc.ca/budget-2024.pdf")
    assert not scoped.allows("https://notbudget.canada.ca/budget-2024.pdf")
    assert not scoped.allows("https://budget.canada.ca.example.org/2024/budget-2024.pdf")
    assert not on_site("https://budget.canada.ca.example.org/a", "budget.canada.ca")


def test_site_filter_ignores_exclusions_quotes_and_non_host_tokens() -> None:
    assert not site_filter("budget 2024 -site:nbc.ca").active
    assert not site_filter('"site:budget.canada.ca" report').active
    assert not site_filter("website:budget.canada.ca report").active
    assert not site_filter("error site:prod timeout").active
    # Explicit option always applies, even for a TLD, and strips scheme/path if given.
    assert site_filter("report", site="gov").allows("https://www.nasa.gov/page")
    assert site_filter("report site:https://Budget.Canada.CA/2024/").hosts == ("budget.canada.ca",)


def test_show_more_is_removed_only_from_the_engine_quote_that_supplied_it() -> None:
    url = "https://example.org/news"
    for marker in (" … ещё.", " … још."):
        tagged = "Match report" + marker
        rows = fuse(
            (
                listing("yandex", {"url": url, "content": tagged}),
                listing("other", {"url": url, "content": "Short"}),
            ),
            None,
        )
        assert rows[0].result.snippet == tagged  # Ranker sees the original winner.
        assert rows[0].listing().snippet == "Match report"
        for engine, text in (
            ("other", tagged),
            ("yandex", tagged + " Next"),
            ("yandex", "Есть ещё."),
        ):
            rows = fuse(
                (
                    listing(engine, {"url": url, "content": text}),
                    listing("yandex", {"url": url, "content": "Tiny"}),
                ),
                None,
            )
            assert rows[0].listing().snippet == text


def test_document_versions_share_votes_and_keep_the_selected_editions_listing() -> None:
    def edition(version: str) -> dict[str, str]:
        return {
            "url": f"https://manual.example/en/{version}/guide",
            "title": "Scheduling tasks",
            "content": f"Edition {version}",
        }

    for query, version in [
        ("scheduling tasks", "stable"),
        ("scheduler v5.1", "5.1"),
        ("scheduler 5.2", "5.2"),
    ]:
        (found,) = fuse(
            (listing("a", edition("5.1"), edition("stable")), listing("b", edition("5.2"))),
            query=query,
        )
        assert found.result.url.endswith(f"/{version}/guide")
        assert found.result.snippet == f"Edition {version}"
        assert found.ranks == (("a", 1), ("b", 1))
        assert found.result.score == 4


def test_document_versions_require_a_document_title_and_a_version_position() -> None:
    for first, second in [
        ("news/2025/report", "news/2026/report"),
        ("invoice/12.30/details", "invoice/19.40/details"),
        ("en/22/journal", "en/23/journal"),
        ("docs/release/17.0/", "docs/release/17.11/"),
        ("page/2/topic", "page/3/topic"),
        ("issue/12/details", "issue/13/details"),
        ("archive/02/file", "archive/03/file"),
        ("news/1.2/report", "news/1.3/report"),
        ("docs/3/intro?lang=en", "docs/3.11/intro?lang=fr"),
    ]:
        found = fuse(
            tuple(
                listing(e, {"url": "https://manual.example/" + path, "title": "Updates"})
                for e, path in zip(("a", "b"), (first, second), strict=True)
            ),
            query="updates",
        )
        assert len(found) == 2
    for a, b in [("3", "3.11"), ("v1.29", "v1.30"), ("5.9", "5.10"), ("stable", "current")]:
        editions = [{"url": f"https://docs.example/{v}/guide", "title": "Guide"} for v in (a, b)]
        assert len(fuse((listing("a", *editions),), query="guide")) == 1
        editions[1]["title"] = "Other guide"
        assert len(fuse((listing("a", *editions),), query="guide")) == 2


def test_javadoc_package_and_class_survive_the_change_to_module_directories() -> None:
    old = {
        "url": "https://manual.example/javase/8/docs/api/sample/util/Bag.html",
        "title": "Bag (Java Platform SE 8 ) - Help Center",
    }
    new = {
        "url": "https://manual.example/en/java/javase/24/docs/api/sample.base/sample/util/Bag.html",
        "title": "Bag (Java SE 24 & JDK 24)",
    }
    other = {**new, "url": new["url"].replace("/util/", "/io/")}
    found = fuse((listing("a", old), listing("b", new, other)), query="sample.util.Bag")
    assert [x.result.url for x in found] == [new["url"], other["url"]]
    assert found[0].result.title == new["title"]
    assert (
        fuse((listing("a", old), listing("b", new)), query="JDK8 Bag")[0].result.url == old["url"]
    )


def test_later_documents_are_ranked_after_an_engines_repeated_editions() -> None:
    rows = listing(
        "a",
        {"url": "https://manual.example/docs/5/guide", "title": "Guide"},
        {"url": "https://manual.example/docs/6/guide", "title": "Guide"},
        {"url": "https://manual.example/docs/faq", "title": "FAQ"},
    )
    other = listing("b", {"url": "https://manual.example/docs/5/guide", "title": "Guide"})
    guide, faq = fuse((rows, other), query="manual")
    assert guide.ranks == (("a", 1), ("b", 1))
    assert faq.ranks == (("a", 2),)


def test_query_listing_counts_do_not_request_a_document_version() -> None:
    versions = listing(
        "a",
        *(
            {"url": f"https://manual.example/docs/{n}/format", "title": "Format reference"}
            for n in (8, 24)
        ),
    )
    assert fuse((versions,), query="top 8 examples of the format")[0].result.url.endswith(
        "/24/format"
    )
