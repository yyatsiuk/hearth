from typing import Any

from hearth.models import SearchResponse
from hearth.search.fusion import EngineList, fuse
from hearth.search.parsing import (
    PLAIN_WORDS_ENGINE,
    RawResult,
    engine_queries,
    has_search_syntax,
    on_site,
    phrase_patterns,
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
    response = SearchResponse(query="pages", results=tuple(f.listing() for f in fused))
    assert response.with_engine_ranks()["results"][0]["engine_ranks"] == {"a": 2, "b": 1}
    # Old raw clients validate SearchResult with extra="forbid".
    assert all("engine_ranks" not in r for r in response.model_dump()["results"])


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


APP = "https://example.com/app.html"


def test_two_client_side_routes_of_one_document_are_two_results() -> None:
    # One script draws a different page for each route: the engines listed two pages.
    fused = fuse(
        (
            listing(
                "a", {"url": APP + "#/north", "title": "North festival", "content": "March 12."}
            ),
            listing(
                "b",
                {"url": APP + "#/south", "title": "South festival", "content": "April 19."},
            ),
        ),
        limit=10,
    )

    rows = {f.result.url: f for f in fused}
    assert set(rows) == {APP + "#/north", APP + "#/south"}
    north, south = rows[APP + "#/north"], rows[APP + "#/south"]
    assert (north.result.title, north.result.snippet, north.ranks) == (
        "North festival",
        "March 12.",
        (("a", 1),),
    )
    assert (south.result.title, south.result.snippet, south.ranks) == (
        "South festival",
        "April 19.",
        (("b", 1),),
    )
    assert north.result.engines == ("a",) and south.result.engines == ("b",)
    # The reply returns the route the engine listed, never the bare document.
    assert [f.listing().url for f in fused] == [f.result.url for f in fused]


def test_one_engine_listing_two_routes_ranks_each_and_a_hash_bang_route_is_a_route() -> None:
    fused = fuse(
        (
            listing("a", {"url": APP + "#!/one"}, {"url": APP + "#!/two"}, {"url": APP}),
            listing("b", {"url": APP + "#!/two"}),
        ),
        limit=10,
    )

    assert {f.result.url: f.ranks for f in fused} == {
        APP + "#!/two": (("a", 2), ("b", 1)),
        APP + "#!/one": (("a", 1),),
        APP: (("a", 3),),
    }


def test_engines_that_list_one_route_share_one_result_across_tracking_and_anchors() -> None:
    fused = fuse(
        (
            listing(
                "a",
                {"url": APP + "?utm_source=feed#/north", "title": "North festival"},
                {"url": APP + "#/south", "title": "South festival"},
            ),
            listing(
                "b", {"url": "https://EXAMPLE.com:443/app.html#/north", "content": "March 12."}
            ),
        ),
        limit=10,
    )

    north = next(f for f in fused if f.result.url.endswith("#/north"))
    assert north.ranks == (("a", 1), ("b", 1))
    assert (north.result.title, north.result.snippet) == ("North festival", "March 12.")
    assert len(fused) == 2


def test_plain_in_page_anchors_are_one_page_and_the_returned_address_has_none() -> None:
    fused = fuse(
        (
            listing("a", {"url": APP + "#install", "title": "Guide"}),
            listing("b", {"url": APP + "#usage", "content": "Run it."}),
            listing("c", {"url": APP + "#page=2"}, {"url": APP + "#:~:text=run"}),
        ),
        limit=10,
    )

    assert [f.result.url for f in fused] == [APP]
    assert fused[0].ranks == (("a", 1), ("b", 1), ("c", 1))


def test_a_page_listed_by_several_engines_gets_its_fields_from_the_same_page() -> None:
    # Once the address is exact, every engine's title and quote describe one page, so the
    # title of one engine and the quote of another read as that page and nothing else.
    fused = fuse(
        (
            listing("a", {"url": APP + "#/north", "title": "North festival", "content": "Dates."}),
            listing(
                "b",
                {
                    "url": APP + "#/north",
                    "title": "North festival dates",
                    "content": "North festival date is March 12.",
                },
            ),
            listing(
                "c",
                {"url": APP + "#/south", "title": "South festival", "content": "April 19."},
            ),
        ),
        limit=10,
        terms=frozenset({"date", "north"}),
    )

    by_url = {f.result.url: f.result for f in fused}
    north = by_url[APP + "#/north"]
    assert north.title == "North festival"
    assert north.snippet == "North festival date is March 12."
    assert "South" not in north.title + north.snippet
    assert by_url[APP + "#/south"].snippet == "April 19."


URL = "https://example.com/transport"
EXPRESS = "The cobalt express runs nightly."
TRAFFIC = "The cobalt shuttle is usually delayed by heavy traffic on the coastal highway."


def test_a_listing_with_the_quoted_phrase_beats_a_longer_one_without_it() -> None:
    phrases = phrase_patterns('"cobalt express"')
    fused = fuse(
        (
            listing("one", {"url": URL, "title": "Cobalt transport", "content": EXPRESS}),
            listing("two", {"url": URL, "title": "Cobalt transport", "content": TRAFFIC}),
        ),
        phrases=phrases,
    )

    assert fused[0].result.snippet == EXPRESS
    assert fused[0].snippet_engine == "one"
    assert fused[0].ranks == (("one", 1), ("two", 1))
    # Without a quoted phrase the longer excerpt still wins.
    assert (
        fuse(
            (
                listing("one", {"url": URL, "content": EXPRESS}),
                listing("two", {"url": URL, "content": TRAFFIC}),
            )
        )[0].result.snippet
        == TRAFFIC
    )


def test_the_listing_that_holds_the_quoted_phrase_gives_its_title_and_excerpt_together() -> None:
    phrases = phrase_patterns('"cobalt express" timetable')
    fused = fuse(
        (
            listing("two", {"url": URL, "title": "Delays on the coast", "content": TRAFFIC}),
            listing("one", {"url": URL, "title": "Night timetable", "content": EXPRESS}),
        ),
        phrases=phrases,
    )

    assert (fused[0].result.title, fused[0].result.snippet) == ("Night timetable", EXPRESS)
    # An engine that has no title for the page still lends the other one its own.
    untitled = fuse(
        (
            listing("two", {"url": URL, "title": "Delays on the coast", "content": TRAFFIC}),
            listing("one", {"url": URL, "content": EXPRESS}),
        ),
        phrases=phrases,
    )
    assert (untitled[0].result.title, untitled[0].result.snippet) == (
        "Delays on the coast",
        EXPRESS,
    )


def test_a_phrase_in_a_title_counts_and_every_phrase_is_wanted_before_length() -> None:
    phrases = phrase_patterns('"cobalt express" "night service"')
    fused = fuse(
        (
            listing("one", {"url": URL, "title": "Cobalt express", "content": "Runs nightly."}),
            listing("two", {"url": URL, "title": "Coast", "content": TRAFFIC}),
            listing(
                "three", {"url": URL, "title": "Coast", "content": "Night service: " + EXPRESS}
            ),
        ),
        phrases=phrases,
    )
    assert fused[0].result.snippet == "Night service: " + EXPRESS


def test_a_repeated_listing_from_one_engine_keeps_the_excerpt_with_the_quoted_phrase() -> None:
    phrases = phrase_patterns('"cobalt express"')
    fused = fuse(
        (listing("one", {"url": URL, "content": TRAFFIC}),),
        additional=(listing("one", {"url": URL, "content": EXPRESS}),),
        phrases=phrases,
    )
    assert fused[0].result.snippet == EXPRESS and fused[0].ranks == (("one", 1),)
