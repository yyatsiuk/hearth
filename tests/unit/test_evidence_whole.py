"""Pages the caller names that fit the reply together are shown whole (evidence.render)."""

from hearth.answers.evidence.compose import render
from hearth.models import SearchResponse, SearchResult
from tests.support.fake_engine import page

QUESTION = "N-565 paper fee for an applicant with a pending N-600 filed on or after April 1, 2024"
URL = "https://www.example.gov/fees"


def fee_page(rows: int) -> str:
    lines = ["# Fee schedule", "", "Edition 11/19/26. Fees for each form and filing method.", ""]
    for i in range(rows):
        lines += [
            f"## Form section {i}",
            "",
            f"Filing method {i}: the applicant pays the listed amount by paper or online, "
            "and a fee waiver may apply to some categories of applicants.",
            "",
        ]
    lines += [
        "## N-565",
        "",
        "Paper filing with a pending N-600 filed on or after April 1, 2024: $260.",
        "",
    ]
    return "\n".join(lines)


def reply(
    markdown: str, max_chars: int, *, urls: tuple[str, ...] = (URL,), named: bool = True
) -> str:
    results = tuple(SearchResult(title=url, url=url) for url in urls)
    docs = tuple(page(url, text=markdown) for url in urls)
    response = SearchResponse(query=QUESTION, results=results)
    return render(response, docs, QUESTION, max_chars, named=named)


def test_one_page_that_fits_is_shown_whole() -> None:
    markdown = fee_page(25)
    text = reply(markdown, 8000)
    assert len(text) <= 8000
    assert "words skipped" not in text and "0 page words omitted" in text
    # Every section of the page, in its own order.
    assert all(f"Filing method {i}:" in text for i in range(25))
    assert text.index("Filing method 3:") < text.index("Filing method 4:") < text.index("$260")


def test_a_named_page_that_fits_is_whole_even_when_one_section_answers() -> None:
    question = "gasket"
    markdown = (
        "## Gasket\n\nThe required gasket torque is 10 Nm.\n\n## Valve\n\n"
        + "The valve seat is ground by hand. " * 12
    )
    response = SearchResponse(query=question, results=(SearchResult(title="Manual", url=URL),))
    docs = (page(URL, text=markdown),)
    named = render(response, docs, question, 2000, named=True)
    assert "10 Nm" in named and "valve seat" in named and "0 page words omitted" in named
    # The same page as a search result is cut to the section that answers.
    found = render(response, docs, question, 2000, named=False)
    assert "10 Nm" in found and "valve seat" not in found


def test_several_short_pages_that_fit_are_shown_whole_in_rank_order() -> None:
    urls = tuple(f"https://example{i}.org/fees" for i in range(3))
    text = reply(fee_page(3), 8000, urls=urls)
    assert "words skipped" not in text and "0 page words omitted" in text
    assert text.index("[1]") < text.index("[2]") < text.index("[3]")
    assert text.count("$260") == 3


def test_a_page_too_long_for_the_reply_is_still_cut_to_passages() -> None:
    text = reply(fee_page(120), 4000)
    assert len(text) <= 4000 and "$260" in text
    assert "Filing method 60:" not in text


def test_a_search_reply_keeps_its_passage_selection() -> None:
    text = reply(fee_page(25), 8000, named=False)
    assert "Filing method 3:" not in text and "$260" in text
