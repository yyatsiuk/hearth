"""One page under two addresses is one result; nothing else is merged."""

from dataclasses import replace
from itertools import permutations

import pytest

from hearth.models import SearchResult
from hearth.search.fusion import FusedResult
from hearth.search.same_page import merge_same_pages


def result(url: str, title: str, engine: str) -> FusedResult:
    found = SearchResult(title=title, url=url, engines=(engine,))
    return FusedResult(result=found, ranks=((engine, 1),))


TITLE = "Jak uzyskać dowód osobisty? - BIP Kraków"


def test_extra_parameters_on_the_same_page_merge_into_the_better_row() -> None:
    ordered = (
        result("https://www.bip.krakow.pl/?dok_id=66764&lid=1000188164&vReg=2", TITLE, "yahoo"),
        result("https://other.example/page", "Something else", "naver"),
        result("https://www.bip.krakow.pl/?dok_id=66764", TITLE, "duckduckgo web"),
    )

    merged = merge_same_pages(ordered)

    assert [m.result.url for m in merged] == [
        "https://www.bip.krakow.pl/?dok_id=66764",
        "https://other.example/page",
    ]
    assert merged[0].result.engines == ("duckduckgo web", "yahoo")
    assert merged[0].ranks == (("yahoo", 1), ("duckduckgo web", 1))


def test_other_values_titles_or_paths_stay_apart() -> None:
    cases = [
        ("https://www.bip.krakow.pl/?dok_id=66764", "https://www.bip.krakow.pl/?dok_id=70000"),
        ("https://www.bip.krakow.pl/?dok_id=66764", "https://www.bip.krakow.pl/?dok_id=66764&x=1"),
        ("https://www.bip.krakow.pl/a?dok_id=1", "https://www.bip.krakow.pl/b?dok_id=1&x=1"),
    ]
    titles = [(TITLE, TITLE), (TITLE, "Wniosek o dowód osobisty"), (TITLE, TITLE)]
    for (first, second), (one, two) in zip(cases, titles, strict=True):
        ordered = (result(first, one, "yahoo"), result(second, two, "naver"))
        assert merge_same_pages(ordered) == ordered, (first, second)


def test_merged_alias_keeps_the_best_observed_rank_per_engine() -> None:
    kept = replace(result("https://manual.example/page", "Fruit", "a"), ranks=(("a", 4),))
    alias = result("http://manual.example/page", "Fruit", "a")
    other = result("https://other.example/page", "Fruit", "b")
    rows = merge_same_pages((kept, other, alias))
    assert [(r.result.url, r.listing().engine_ranks) for r in rows] == [
        (kept.result.url, {"a": 1}),
        (other.result.url, {"b": 1}),
    ]


def test_www_and_bare_host_merge_keeping_better_place_and_its_address() -> None:
    www_first = (
        result(
            "https://www.budget.canada.ca/2024/report-rapport/budget-2024.pdf",
            "PDF Budget 2024 - Canada",
            "yahoo",
        ),
        result(
            "https://budget.canada.ca/2024/report-rapport/budget-2024.pdf",
            "Budget 2024",
            "yandex",
        ),
    )
    merged = merge_same_pages(www_first)
    assert [m.result.url for m in merged] == [
        "https://www.budget.canada.ca/2024/report-rapport/budget-2024.pdf"
    ]
    assert merged[0].result.title == "PDF Budget 2024 - Canada"
    assert merged[0].result.engines == ("yahoo", "yandex")
    assert merged[0].ranks == (("yahoo", 1), ("yandex", 1))

    # Bare host placed first keeps its bare address; scheme differences still merge.
    bare_first = (
        result("https://budget.canada.ca/2024/report-rapport/budget-2024.pdf", "Budget", "yandex"),
        result("https://other.example/item", "Other", "naver"),
        result(
            "http://www.budget.canada.ca/2024/report-rapport/budget-2024.pdf",
            "PDF Budget 2024 - Canada",
            "yahoo",
        ),
    )
    merged_bare = merge_same_pages(bare_first)
    assert [m.result.url for m in merged_bare] == [
        "https://budget.canada.ca/2024/report-rapport/budget-2024.pdf",
        "https://other.example/item",
    ]
    assert merged_bare[0].result.engines == ("yahoo", "yandex")


def test_other_subdomains_paths_queries_and_ports_do_not_merge() -> None:
    cases = [
        # Other subdomain (not leading www.)
        (
            "https://docs.budget.canada.ca/2024/report.pdf",
            "https://budget.canada.ca/2024/report.pdf",
        ),
        (
            "https://www2.budget.canada.ca/2024/report.pdf",
            "https://budget.canada.ca/2024/report.pdf",
        ),
        # Different path
        (
            "https://www.budget.canada.ca/2024/report.pdf",
            "https://budget.canada.ca/2024/summary.pdf",
        ),
        # Different query
        (
            "https://www.budget.canada.ca/2024/report.pdf?lang=en",
            "https://budget.canada.ca/2024/report.pdf?lang=fr",
        ),
        # Different non-default port
        (
            "https://www.budget.canada.ca:8443/2024/report.pdf",
            "https://budget.canada.ca/2024/report.pdf",
        ),
    ]
    for first, second in cases:
        ordered = (result(first, "Title A", "yahoo"), result(second, "Title B", "yandex"))
        assert merge_same_pages(ordered) == ordered, (first, second)


def _listing(url: str, title: str, snippet: str, engine: str = "one") -> FusedResult:
    return FusedResult(
        SearchResult(url=url, title=title, snippet=snippet, engines=(engine,)), ((engine, 1),)
    )


def test_publisher_addresses_and_renamed_pages_use_one_slot() -> None:
    title = "Live standings for the autumn championship"
    snippet = "The final standings of the autumn championship are available on this page."
    for first, second in [
        ("press.example.org/match/final", "press.example.co.uk/match/final"),
        ("mobile.example.org/match/final", "example.org/match/final"),
        ("example.org/old-address", "example.org/new-address"),
    ]:
        a = _listing("https://" + first, title, snippet)
        b = _listing("https://" + second, title, snippet, "two")
        (merged,) = merge_same_pages((a, b))
        assert merged.result.url == a.result.url
        assert merged.ranks == (("one", 1), ("two", 1))


def test_an_extra_directory_with_the_same_file_and_long_quote() -> None:
    snippet = "Release dates and support periods for all maintained editions. " * 4
    a = _listing("https://example.org/releases.html", "Active releases", snippet)
    b = _listing(
        "https://example.org/category/releases.html?refresh=1", "Archive - Releases", snippet
    )
    assert len(merge_same_pages((a, b))) == 1
    different_quote = _listing(b.result.url, b.result.title, "An archive of earlier releases.")
    assert merge_same_pages((a, different_quote)) == (a, different_quote)
    other = _listing("https://example.org/category/index.html", b.result.title, snippet)
    assert merge_same_pages((a, other)) == (a, other)


def test_distinct_identifiers_editions_and_sites_keep_their_slots() -> None:
    for one, two in [
        ("press.example.org/scores", "press.other.org/scores"),
        ("tenant1.example.org/scores", "tenant2.example.org/scores"),
        ("example.org/2024/scores", "example.org/2025/scores"),
        ("example.org/articles/933", "example.org/articles/934"),
        ("example.org/scores?id=933", "example.org/scores?id=934"),
    ]:
        results = tuple(
            _listing("https://" + url, "Scores", "The final championship results for this edition.")
            for url in (one, two)
        )
        assert merge_same_pages(results) == results


def test_content_selecting_parameters_are_distinct_even_with_identical_listings() -> None:
    for parameter in ("locale=en", "search=", "permalink_comment_id=723"):
        first = _listing(
            "https://example.org/article", "Release notes", "Some changes in this release"
        )
        second = _listing(
            first.result.url + "?" + parameter, first.result.title, first.result.snippet
        )
        assert merge_same_pages((first, second)) == (first, second)


@pytest.mark.parametrize(
    ("left", "right", "slots"),
    [
        ("www.bbc.co.uk", "bbc.com", 1),
        ("news.bbc.co.uk", "news.bbc.com", 1),
        ("news.league.co.zz", "news.league.com", 1),
        ("x.com.au", "x.com", 1),
        ("user.github.io", "user.github.com", 2),
        ("127.0.0.1", "127.0.0.2", 2),
        ("[::1]", "[::2]", 2),
        ("printer", "printer.org", 2),
        ("www.printer", "printer", 2),
        ("www.127.0.0.1", "127.0.0.1", 2),
    ],
)
def test_publisher_address_shapes(left: str, right: str, slots: int) -> None:
    rows = tuple(
        _listing(f"https://{h}/table", "League table", "Final scores") for h in (left, right)
    )
    assert len(merge_same_pages(rows)) == slots


def test_publisher_home_pages_need_matching_snippets() -> None:
    a = _listing("https://example.co.uk/", "Home", "Local services")
    b = _listing("https://example.com/", "Home", "Global services")
    assert merge_same_pages((a, b)) == (a, b)


def test_matching_the_shorter_address_also_matches_its_publisher_alias() -> None:

    urls = [
        "https://press.example.com/release?ref=1",
        "https://press.example.com/release",
        "https://press.example.co.uk/release",
    ]
    for seq in permutations(urls):
        assert (
            len(
                merge_same_pages(
                    tuple(_listing(u, "Latest release", "The current download") for u in seq)
                )
            )
            == 1
        )


def test_hosting_service_cannot_join_distinct_tenant_snippets() -> None:
    hosts = ("tenant-one.example.io", "example.io", "example.com", "tenant-one.example.com")
    rows = tuple(_listing(f"https://{h}/about", "About", h) for h in hosts)
    assert len(merge_same_pages(rows)) == 3
