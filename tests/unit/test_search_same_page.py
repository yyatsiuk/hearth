"""One page under two addresses is one result; nothing else is merged."""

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
