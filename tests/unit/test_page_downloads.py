"""A query that matches nothing names the page's own data downloads, only those it links."""

from hearth.output.page_downloads import data_downloads
from hearth.output.render import render_document
from hearth.tools.caller import replying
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
    found = data_downloads(links + " [.csv](https://example.com/a.csv)", URL)
    assert [address for _, address in found] == [f"https://example.com/{n}.csv" for n in "abc"]


def test_a_label_or_an_address_can_name_the_file_and_images_do_not() -> None:
    markdown = (
        "[Download the data](https://example.com/data) "
        "[table](https://example.com/files/table.xlsx) "
        "![csv chart](https://example.com/csv.png) [About](https://example.com/about)"
    )
    # A link naming a file type comes before one that only says "download".
    assert [a for _, a in data_downloads(markdown, URL)] == [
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


def test_a_download_hint_names_actual_files_and_skips_redirects_and_navigation() -> None:
    markdown = CHART + "\n".join(
        [
            "[Download CSV](https://example.com/series#download)",
            "[Download section](https://example.com/guide#files)",
            "[Download the guide](https://elsewhere.example/open/looks-like-csv)",
            "[CSV](https://elsewhere.example/redirect?url=https://example.com/table.csv)",
            "[Mirrored CSV](https://elsewhere.example/https%3A%2F%2Fexample.com%2Ftable.csv)",
            "[Download](https://example.com/training.csv.html)",
            "[CSV](https://example.com/" + "a" * 195 + ".csv)",
            "[Download guidelines](https://example.com/files/report.pdf)",
        ]
    )
    header = reply(markdown).partition("--- page content")[0]
    hint = next(line for line in header.splitlines() if "page links" in line)
    assert "https://example.com/files/report.pdf" in hint
    assert "series#" not in hint and "guide#" not in hint and "elsewhere" not in hint
    assert "training" not in hint and "aaaa" not in hint
    assert "values" not in hint


def test_no_hint_when_download_is_only_a_link_label_or_a_long_address() -> None:
    markdown = CHART + (
        "[Download](https://example.com/about-downloads) "
        "[PDF](https://elsewhere.example/go?format=csv&id=2) "
        "[CSV](https://example.com/" + "a" * 190 + ".csv)"
    )
    assert "The page links" not in reply(markdown).partition("--- page content")[0]


def test_datasets_keep_their_format_even_when_it_is_a_route_or_a_zipped_table() -> None:
    text = (
        "[rates](https://example.com/history/monthly/csv?start=2020) "
        "[CSV (.zip)](https://static.example/files/monthly.zip) "
        "[Download XLS](https://example.com/downloads/holdings/) "
        "[Read the cited paper](https://example.com/related.pdf)"
    )
    assert [label for label, _ in data_downloads(text, URL)] == [
        "rates",
        "CSV (.zip)",
        "Download XLS",
    ]
    assert not data_downloads("[A reference](https://example.com/paper.pdf)", URL)


def test_downloads_heading_includes_a_pdf_with_an_ordinary_title() -> None:
    text = CHART + (
        "## Downloads\n\n[Guidelines](https://example.com/report.pdf)\n\n"
        "## References\n\n[Other paper](https://example.com/cited.pdf)"
    )
    assert data_downloads(text, URL) == (("Guidelines", "https://example.com/report.pdf"),)
    with replying("cli", "scrape"):
        assert "Use hearth scrape URL to read a file." in reply(text)
    with replying("mcp", "scrape"):
        assert "Use scrape(url) to read a file." in reply(text)


def test_link_back_to_the_read_document_is_not_a_data_download() -> None:
    for target in ("/data", "/values.csv"):
        page_url = f"https://EXAMPLE.com:443{target}?year=2024#chart"
        links = (
            f"[Download the data](https://example.com{target}?year=2024) "
            f"[Download the data](https://example.com{target}?year=2023)"
        )
        assert data_downloads(links, page_url) == (
            ("Download the data", f"https://example.com{target}?year=2023"),
        )


def test_download_hint_skips_link_examples_and_resumes_after_the_closing_fence() -> None:
    text = (
        "## Downloads\n\n"
        "````markdown\n"
        "```\n[Example](https://example.com/inside.csv)\n```\n"
        "[Still in the example](https://example.com/inside.xlsx)\n````\n\n"
        "For example, `[Data](https://example.com/inline.csv)`.\n\n"
        "[Guidelines](https://example.com/real.pdf)"
    )
    assert data_downloads(text, URL) == (("Guidelines", "https://example.com/real.pdf"),)
