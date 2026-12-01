"""One page under two addresses is one result; nothing else is merged."""

from itertools import permutations

import pytest

from hearth.models import SearchResult
from hearth.search.fusion import FusedResult
from hearth.search.same_page import merge_same_pages


@pytest.fixture(autouse=True)
def invented_suffixes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("hearth.search.public_suffix.rules", lambda: {"com", "org", "co.uk"})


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


def test_alternate_publisher_stays_inside_registered_domain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "hearth.search.public_suffix.rules",
        lambda: {
            "org",
            "com",
            "co.uk",
            "school.zone",
            "hosting.org",
            "*.district.zone",
            "!city.district.zone",
        },
    )
    for left, right, size in [
        ("press.acme.school.zone", "press.acme.com", 1),
        ("press.city.district.zone", "press.city.com", 1),
        ("north.district.zone", "district.zone", 2),
        ("tenant.hosting.org", "hosting.org", 2),
        ("one.hosting.org", "two.hosting.org", 2),
    ]:
        rows = tuple(
            _listing(f"https://{h}/table", "League table", "Final scores") for h in (left, right)
        )
        assert len(merge_same_pages(rows)) == size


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


def test_dated_category_copy_with_different_excerpts_prefers_the_article() -> None:
    article = _listing(
        "https://example.org/releases.html",
        "Active widget releases",
        "Feb 25, 2026 · Each widget receives maintenance and a stable release.",
    )

    def wrapper(day: int, extra: str = "") -> FusedResult:
        return _listing(
            "https://example.org/category/releases.html" + extra,
            "Widget archive - Releases",
            f"Feb {day}, 2026 · A widget release has a stable maintenance phase.",
            "two",
        )

    for order in ((wrapper(25), article), (article, wrapper(25))):
        (merged,) = merge_same_pages(order)
        assert merged.result.url == article.result.url
        assert merged.result.title == article.result.title
        assert merged.result.engines == ("one", "two")
    for other in (
        wrapper(24),
        wrapper(25, "?page=2"),
        _listing(
            "https://example.org/category/releases.html",
            "Harbor archive - Releases",
            "Feb 25, 2026 · The current shipping schedule.",
        ),
    ):
        assert len(merge_same_pages((other, article))) == 2
