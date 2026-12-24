"""A reply to a query also shows how the page begins, and shows a short page whole."""

from hearth.models import DocStats, Document
from hearth.output.document import render_document
from hearth.output.document.opening import opening_end
from tests.support.fake_engine import page

URL = "https://example.org/item"
LABEL = "Start of the page:"
FIRST = "Aurora kettle, list price 49 dollars, holds two litres."


def filler(count: int, first: int = 0) -> str:
    return "\n\n".join(
        f"## Note {n}\n\nRoutine remark number {n} about shipping schedules and storage rooms."
        for n in range(first, first + count)
    )


def long_page(extra: str = "") -> Document:
    text = f"{FIRST}\n\n{filler(200)}\n\n## Warranty\n\nThe warranty lasts seven years.{extra}"
    return page(URL, text=text)


def test_a_short_page_is_shown_whole_in_its_own_order() -> None:
    doc = page(
        URL, text=f"{FIRST}\n\n{filler(80)}\n\n## Warranty\n\nThe warranty lasts seven years."
    )
    assert 4600 < len(doc.markdown) <= 12_000
    reply = render_document(doc, query="how long is the warranty")
    assert doc.markdown in reply
    assert "Showing the whole document" in reply
    assert LABEL not in reply and "Passages for" not in reply


def test_a_long_page_leads_with_its_opening_then_the_passages() -> None:
    reply = render_document(long_page(), query="how long is the warranty")
    assert reply.index(LABEL) < reply.index("Aurora kettle") < reply.index("seven years")
    assert "Passages for" in reply and "Routine remark number 199" not in reply
    assert reply.count("Aurora kettle") == 1


def test_a_passage_inside_the_opening_is_not_repeated() -> None:
    reply = render_document(long_page(), query="Aurora kettle list price warranty")
    assert reply.count(FIRST) == 1
    assert "seven years" in reply


def test_a_size_an_offset_a_section_or_the_full_page_leaves_the_reply_alone() -> None:
    doc = long_page()
    for options in ({"max_chars": 5000}, {"offset": 100}, {"offset": 0}, {"section": "1"}):
        assert LABEL not in render_document(doc, query="warranty", **options), options


def test_data_records_and_video_are_left_alone() -> None:
    doc = long_page()
    for update in (
        {"content_type": "video"},
        {"content_type": "adapter"},
        {"meta": {"delimited": "true"}},
        {"meta": {"table_preview": "true"}},
    ):
        reply = render_document(doc.model_copy(update=update), query="warranty")
        assert LABEL not in reply, update


def test_the_opening_ends_at_a_line_and_outside_code() -> None:
    text = "intro line\n\n" + "```\n" + "x = 1\n" * 900 + "```\n\nafter"
    assert text[: opening_end(text)].strip() == "intro line"
    table = "| a | b |\n| - | - |\n" + "| 1 | 2 |\n" * 600
    assert table[: opening_end(table)].endswith("|\n")
    assert len(table[: opening_end(table)]) <= 3500


def test_the_word_count_includes_the_opening() -> None:
    doc = long_page()
    doc = doc.model_copy(update={"stats": DocStats(words=len(doc.markdown.split()))})
    reply = render_document(doc, query="how long is the warranty")
    shown = int(reply.split("showing about ")[1].split()[0].replace(",", ""))
    assert shown > 400


def test_a_short_page_that_lacks_only_its_pictures_stays_as_it_was() -> None:
    doc = page(
        URL, text="## Hall\n\n[[Image: a map]](https://example.org/map)\n\nOpen daily at nine."
    )
    assert "Image:" not in render_document(doc, query="when is the hall open daily")


def test_a_pdf_page_label_goes_with_the_passage_the_opening_shows() -> None:
    text = f"<!-- page 1 -->\n\n{FIRST}\n\n{filler(200)}\n\n<!-- page 2 -->\n\nThe warranty lasts."
    reply = render_document(page(URL, text=text), query="Aurora kettle price warranty")
    assert reply.count("Aurora kettle, list price") == 1 and "[page 1]" not in reply


def test_passages_that_all_lie_in_the_opening_leave_no_empty_block() -> None:
    reply = render_document(long_page(), query="Aurora")
    assert reply.count(FIRST) == 1 and LABEL in reply


PARAGRAPH = " ".join(f"Clause {n} of the deed names the parcel and its owner." for n in range(95))


def test_one_long_first_paragraph_opens_at_the_end_of_a_sentence() -> None:
    for text in (PARAGRAPH, f"# Deed\n\n{PARAGRAPH}"):
        assert len(PARAGRAPH) > 5000
        cut = text[: opening_end(text)]
        assert 3300 < len(cut) <= 3500 and cut.rstrip().endswith("owner.")
    words = "parcel " * 800
    assert words[: opening_end(words)].endswith("parcel ")


def test_a_long_first_line_is_not_cut_inside_a_table_row_code_or_a_link() -> None:
    row = "# Deed\n\n| " + "cell text. " * 500 + "|"
    assert row[: opening_end(row)] == "# Deed\n\n"
    code = "Intro\n\n```\n" + "x = 1. " * 800 + "\n```"
    assert code[: opening_end(code)] == "Intro\n\n"
    linked = "a " * 1740 + "[the long label of a link](https://example.org/a) " + "b " * 500
    assert linked[: opening_end(linked)].rstrip().endswith("a a")


def test_the_part_of_a_long_paragraph_in_the_opening_is_not_repeated() -> None:
    text = f"{PARAGRAPH}\n\n{filler(150)}"
    reply = render_document(page(URL, text=text), query="Clause 3 deed parcel owner")
    assert LABEL in reply
    assert reply.count("Clause 3 of the deed") == 1 and reply.count("Clause 40 of the deed") == 1
