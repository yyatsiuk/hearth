"""A read page's passages can leave out a value its search excerpt held."""

from datetime import UTC, datetime

from hearth.answers.evidence.compose import render
from hearth.answers.evidence.excerpt_values import excerpt_values, page_line
from hearth.models import Document, SearchResponse, SearchResult

QUESTION = "who wrote the river bridge handbook and when was the author born"
EXCERPT = "Ann Example, handbook author, kept a studio on Lisbon Harbour."


def _doc(url: str, markdown: str) -> Document:
    return Document(
        url=url,
        final_url=url,
        title=markdown.split("\n", 1)[0].lstrip("# "),
        markdown=markdown,
        status="ok",
        content_type="html",
        tier="direct",
        fetched_at=datetime(2026, 1, 1, tzinfo=UTC),
    )


def _reply(studio: str, max_chars: int = 4000) -> str:
    urls = [f"https://{name}.example/" for name in "abcd"]
    handbook = (
        "# River bridge handbook\n\nThe river bridge handbook was written by Ann Example. "
        + "It covers piers and spans. " * 30
    )
    author = (
        "# Ann Example\n\nAnn Example is the author who wrote the river bridge handbook. "
        + "The handbook has many editions. " * 60
        + f"\n\n## Rooms\n\n{studio}"
    )
    results = tuple(
        SearchResult(
            title=f"Result {i}",
            url=url,
            snippet=EXCERPT if i == 3 else "About the river bridge handbook.",
        )
        for i, url in enumerate(urls)
    )
    texts = (handbook, handbook, handbook, author)
    docs = [_doc(url, f"{text} {i}") for i, (url, text) in enumerate(zip(urls, texts, strict=True))]
    return render(SearchResponse(query=QUESTION, results=results), docs, QUESTION, max_chars)


def test_a_value_of_the_excerpt_missing_from_the_passages_is_shown_as_the_page_says_it() -> None:
    reply = _reply("Ann kept a studio on Lisbon Harbour.")

    assert "Also on this page: Ann kept a studio on Lisbon Harbour." in reply


def test_a_value_the_page_no_longer_holds_is_not_shown() -> None:
    reply = _reply("Ann kept a studio on Porto Harbour.")

    assert "Also on this page: Ann kept a studio on Porto Harbour." in reply
    assert "Lisbon" not in reply


def test_the_added_line_never_takes_a_source_or_the_reply_past_its_budget() -> None:
    shown = 0
    for max_chars in range(1000, 2600, 20):
        reply = _reply("Ann kept a studio on Lisbon Harbour.", max_chars)
        without = _reply("Nothing else is told here.", max_chars)

        shown += "Also on this page:" in reply
        assert len(reply) <= max_chars
        assert all(f"[{i}]" in reply for i in range(1, 5) if f"[{i}]" in without), max_chars
    assert shown


def test_only_excerpt_sentences_about_the_question_give_values() -> None:
    snippet = "Visit Porto in 2031. Ann Example, the handbook author, was born in 1842."

    assert excerpt_values(snippet, QUESTION) == frozenset({"Example", "1842"})


def test_a_line_must_share_words_with_the_excerpt_and_hold_the_whole_value() -> None:
    values = frozenset({"1842"})
    told = "Ann Example, author, born 9 December 1842 in Lisbon."

    assert (
        page_line("Order 1842 shipped.\nPart 18420 is Ann Example the author.", values, told) == ""
    )
    long = "word " * 100 + "Ann Example was born 9 December 1842. " + "word " * 100
    line = page_line(long.replace(". w", " w"), values, told)
    assert "1842" in line and len(line) <= 204
