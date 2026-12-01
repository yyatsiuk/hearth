"""A query that matches nothing names the page's own data downloads, only those it links."""

from hearth.output import render_document
from hearth.page_downloads import data_downloads
from tests.support.fake_engine import page

URL = "https://example.com/series"
CHART = "# Monthly rate\n\nChart axis: 2021 JAN 2021 FEB 2021 MAR\n\n"


def reply(text: str, query: str = "2022 December value") -> str:
    return render_document(page(URL, text=text), query=query)


def test_a_csv_link_is_named_in_one_line_when_nothing_matches() -> None:
    text = reply(CHART + "Download as: [.csv](https://example.com/get?format=csv&id=7)\n")
    lines = [line for line in text.splitlines() if line.startswith("The page links data")]
    assert len(lines) == 1
    assert "https://example.com/get?format=csv&id=7" in lines[0]
    assert text.index("Nothing matched") < text.index(lines[0])


def test_no_line_without_a_data_link() -> None:
    text = reply(CHART + "[Home](https://example.com/) [Image](https://example.com/chart.png)\n")
    assert "data downloads" not in text


def test_no_line_when_the_query_matches() -> None:
    text = reply(CHART + "2022 December value is 10.5 [.csv](https://example.com/a.csv)\n")
    assert "Nothing matched" not in text and "data downloads" not in text


def test_at_most_three_distinct_links_in_page_order() -> None:
    links = " ".join(f"[.csv](https://example.com/{n}.csv)" for n in "abcde")
    found = data_downloads(links + " [.csv](https://example.com/a.csv)")
    assert [address for _, address in found] == [f"https://example.com/{n}.csv" for n in "abc"]


def test_a_label_or_an_address_can_name_the_file_and_images_do_not() -> None:
    markdown = (
        "[Download the data](https://example.com/data) "
        "[table](https://example.com/files/table.xlsx) "
        "![csv chart](https://example.com/csv.png) [About](https://example.com/about)"
    )
    # A link naming a file type comes before one that only says "download".
    assert [a for _, a in data_downloads(markdown)] == [
        "https://example.com/files/table.xlsx",
        "https://example.com/data",
    ]


def test_a_named_word_the_text_lacks_also_brings_the_line() -> None:
    text = reply(
        CHART + "Axis: 2022 DEC 2023 JAN\n\nDownload [.csv](https://example.com/s.csv)\n",
        query="2022 DEC: what is the Value for the rate?",
    )
    assert "does not contain" in text
    assert "https://example.com/s.csv" in text.split("--- page content")[0]
