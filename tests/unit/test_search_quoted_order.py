"""Under a quoted search the reply says which results show the quoted words."""

import re

from hearth.models import EngineHealth, SearchResponse, SearchResult
from hearth.output.render import render_batch_search, render_search
from hearth.search.output import render_search_json
from hearth.search.snippet_parts import DATES, PASSAGE, SnippetParts, joined
from tests.support.fake_engine import page

LINE = (
    "The results below do not show the quoted words «amber kettle»; the pages may still hold them."
)
NO_RESULT = "No result contains the quoted phrase «amber kettle»."
QUERY = '"amber kettle" care'
HEALTH = (EngineHealth(name="alpha", ok=True),)
LONG = "Notes on rinsing and drying a teapot at home. " * 12


def result(
    n: int,
    *,
    title: str = "",
    quote: str = LONG,
    passage: str = "",
    dates: str = "",
    text: str = "",
    slug: str = "item",
) -> SearchResult:
    address = f"https://shop{n}.example/guides/{slug}-{n}/a-rather-long-page-name"
    return SearchResult(
        title=title or f"Guide {n}",
        url=address,
        snippet=joined(SnippetParts(quote, passage, dates)),
        document=page(address, text=text) if text else None,
    )


def response(*results: SearchResult, query: str = QUERY, **fields: object) -> SearchResponse:
    return SearchResponse(query=query, results=results, engines=HEALTH, **fields)


def titles(reply: str) -> list[tuple[str, str]]:
    return re.findall(r"^(\d+)\. (Guide \d+)", reply, re.M)


def listing(reply: str, title: str) -> str:
    return re.split(r"^(?=\d+\. )|^--- ", reply.split(f". {title}\n", 1)[1], flags=re.M)[0]


def test_results_that_show_the_words_come_first_and_one_line_divides_them() -> None:
    reply = render_search(
        response(
            result(1),
            result(2, quote="The amber kettle pours well."),
            result(3),
            result(4, title="Guide 4: Amber Kettle"),
        )
    )
    assert titles(reply) == [("1", "Guide 2"), ("2", "Guide 4"), ("3", "Guide 1"), ("4", "Guide 3")]
    assert reply.count(LINE) == 1
    assert reply.index("2. Guide 4") < reply.index(LINE) < reply.index("3. Guide 1")


def test_a_result_below_the_line_is_short_and_keeps_its_address_and_dates() -> None:
    weak = result(1, passage="A long passage about teapots. " * 5, dates="updated 2 March 2025")
    reply = render_search(response(weak, result(2, quote="An amber kettle. " + LONG)))
    short = listing(reply, "Guide 1")
    assert f"   {weak.url}\n" in short
    assert f"{DATES}updated 2 March 2025" in short
    assert PASSAGE not in short
    quote = short.splitlines()[1].strip()
    assert quote.startswith("Notes on rinsing") and len(quote) <= 180
    assert len(listing(reply, "Guide 2").splitlines()[1]) > 400


def test_address_passage_and_page_text_count_and_read_text_stays() -> None:
    reply = render_search(
        response(
            result(1, text="# Teapots\n\nOnly teapots are described here."),
            result(2, text="# Care\n\nRinse the **amber** kettle weekly."),
            result(3, slug="amber-kettle"),
            result(4, passage="Our amber kettle is made of glass."),
        )
    )
    assert [title for _, title in titles(reply)] == ["Guide 2", "Guide 3", "Guide 4", "Guide 1"]
    assert reply.index("3. Guide 4") < reply.index(LINE) < reply.index("4. Guide 1")
    assert "Only teapots are described here." in reply.split(LINE)[1]


def test_words_split_between_two_parts_do_not_count() -> None:
    split_words = result(1, quote="A shade of amber", passage="kettle sizes vary.")
    reply = render_search(response(split_words, result(2, quote="An amber kettle.")))
    assert titles(reply) == [("1", "Guide 2"), ("2", "Guide 1")]


def test_several_phrases_must_all_show() -> None:
    reply = render_search(
        response(
            result(1, quote="An amber kettle."),
            result(2, quote="An amber kettle on a slate tray."),
            query='"amber kettle" "slate tray"',
        )
    )
    assert titles(reply) == [("1", "Guide 2"), ("2", "Guide 1")]
    assert "do not show all the quoted words «amber kettle», «slate tray»;" in reply


def test_nothing_changes_without_quotes_or_when_all_or_none_show_the_words() -> None:
    holds, lacks = result(2, quote="An amber kettle. " + LONG), result(1)
    for reply in (
        render_search(response(lacks, holds, query="amber kettle care")),
        render_search(response(holds, result(3, quote="amber kettle " + LONG))),
        render_search(response(lacks, result(3), warnings=(NO_RESULT,))),
    ):
        assert "results below" not in reply
        assert len(listing(reply, "Guide 1" if "Guide 1" in reply else "Guide 2")) > 500
    assert NO_RESULT in render_search(response(lacks, warnings=(NO_RESULT,)))


def test_page_text_that_holds_the_words_withdraws_the_no_result_warning() -> None:
    found = result(2, text="# Care\n\nRinse the amber kettle weekly.")
    reply = render_search(response(result(1), found, warnings=(NO_RESULT,)))
    assert NO_RESULT not in reply and LINE in reply


def test_the_json_reply_keeps_its_order_and_fields() -> None:
    reply = response(result(1), result(2, quote="An amber kettle."), warnings=("kept",))
    data = reply.with_engine_ranks()
    assert render_search_json(reply).index("shop1.") < render_search_json(reply).index("shop2.")
    assert data["results"][0]["snippet"] == reply.results[0].snippet
    assert "results below" not in render_search_json(reply)


def test_a_fitting_batch_divides_each_query() -> None:
    reply = render_batch_search([response(result(1), result(2, quote="An amber kettle."))])
    assert titles(reply) == [("1", "Guide 2"), ("2", "Guide 1")]
    assert reply.count(LINE) == 1


def test_a_shortened_batch_gives_the_room_to_the_results_that_show_the_words() -> None:
    passage = "The amber kettle holds two litres. " + "Fill it below the mark. " * 60
    listed = [result(n, passage="Teapot notes. " * 100) for n in range(1, 9)]
    listed += [result(n, quote="An amber kettle. " + LONG, passage=passage) for n in (9, 10)]
    reply = render_batch_search([response(*listed) for _ in range(4)], max_chars=10_000)
    assert len(reply) <= 10_000 and "Shortened to fit" in reply
    for section in reply.split(f"Search: {QUERY}")[1:]:
        assert [title for _, title in titles(section)][:2] == ["Guide 9", "Guide 10"]
        assert section.count(PASSAGE) == 2
        assert "Teapot notes" not in section
        numbers = [int(number) for number, _ in titles(section)]
        assert numbers == list(range(1, len(numbers) + 1))
        if len(numbers) > 2:
            assert section.index("2. Guide 10") < section.index(LINE) < section.index("3. Guide ")
        else:
            assert LINE not in section and "results 3-10" in section
