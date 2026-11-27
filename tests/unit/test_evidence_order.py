"""The body's own page first; a live page before its archive (evidence.render)."""

from hearth.evidence import render
from hearth.models import SearchResponse, SearchResult
from tests.support.fake_engine import page

TEXT = (
    "Isolation guidance: stay home and away from others until symptoms improve overall and "
    "you have had no fever for at least 24 hours without fever-reducing medicine. "
)


def reply(question: str, listed: list[tuple[str, str, str]]) -> str:
    response = SearchResponse(
        query=question,
        results=tuple(SearchResult(title=title, url=url) for url, title, _ in listed),
    )
    docs = tuple(page(url, text=text) for url, _, text in listed)
    return render(response, docs, question, 4000)


def headers(text: str) -> list[str]:
    return [line for line in text.splitlines() if line[:1] == "[" and line[1:2].isdigit()]


def test_the_bodys_own_page_is_listed_first_whatever_its_rank() -> None:
    question = "CDC guidance how long to stay home with COVID-19 isolation"
    text = reply(
        question,
        [
            ("https://healthblog.example.com/covid", "COVID isolation explained", TEXT * 4),
            ("https://news.example.com/covid", "How long to stay home", TEXT * 3),
            ("https://www.cdc.gov/covid/isolation", "Isolation | COVID-19 | CDC", TEXT),
        ],
    )
    first = headers(text)[0]
    assert first.startswith("[3] ") and "publisher's own page" in first


def test_a_live_page_precedes_its_archived_copy() -> None:
    question = "CDC guidance how long to stay home with COVID-19 isolation"
    text = reply(
        question,
        [
            ("https://archive.cdc.gov/covid/isolation", "Isolation | CDC", TEXT * 4),
            ("https://www.cdc.gov/covid/isolation", "Isolation | COVID-19 | CDC", TEXT),
        ],
    )
    lines = headers(text)
    assert lines[0].startswith("[2] ") and lines[-1].startswith("[1] ")
    assert "archived copy" in lines[-1] and "publisher's own page" not in lines[-1]


def test_any_archived_copy_follows_the_live_pages() -> None:
    question = "how long to stay home with COVID isolation"
    text = reply(
        question,
        [
            (
                "https://web.archive.org/web/2023/https://healthblog.example.com/covid",
                "COVID",
                TEXT * 4,
            ),
            ("https://news.example.com/covid", "How long to stay home", TEXT),
        ],
    )
    lines = headers(text)
    assert lines[0].startswith("[2] ") and "archived copy" in lines[-1]
