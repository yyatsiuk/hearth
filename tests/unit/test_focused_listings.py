"""A listing keeps each item's name with its price or "free", date and time."""

from hearth.answers.passages.blocks import blocks
from hearth.answers.passages.column_runs import column_tables
from hearth.answers.passages.select import select


def _schedule() -> str:
    dates = "\n\n".join(
        f"[Brindlesong\n\nQuill Lantern Theatre\n\nSat, Dec {n}, 2026\n\n7:00pm\n\n"
        f"from ${300 + n}.00](https://example.com/e/{n})"
        for n in range(1, 40)
    )
    return (
        "## Brindlesong Event\n\nSat, Dec 5, 2026\n\n1:00pm\n\nQuill Lantern Theatre\n\n"
        "Tickets from $544.00\n\nPricing by Section\n\nPERFORMANCE DATE\n\nPERFORMANCE TIME\n\n"
        "SECTION\n\nLOW PRICE\n\nHIGH PRICE\n\nSat, Dec 5, 2026\n\n1:00pm\n\nOrchestra\n\n"
        "$544.00\n\n$844.00\n\nSat, Dec 5, 2026\n\n1:00pm\n\nFront Mezzanine\n\n$544.00\n\n"
        f"$744.00\n\n## Brindlesong Schedule\n\n{dates}"
    )


def test_column_labels_and_their_values_written_as_lines_are_read_as_a_table() -> None:
    # The section and both prices belong to the same performance, even across line breaks.
    page = column_tables(blocks(_schedule(), 30_000))
    table = next(b.text for b in page if b.kind == "table")
    assert table.splitlines()[0] == (
        "| PERFORMANCE DATE | PERFORMANCE TIME | SECTION | LOW PRICE | HIGH PRICE |"
    )
    assert "| Sat, Dec 5, 2026 | 1:00pm | Front Mezzanine | $544.00 | $744.00 |" in table


def test_a_question_naming_columns_of_a_small_table_gets_that_table() -> None:
    query = "section low price high price fees price tickets from"
    text = select(_schedule(), query, 30_000).text
    assert "| Sat, Dec 5, 2026 | 1:00pm | Orchestra | $544.00 | $844.00 |" in text
    assert len(text) < 1500


def _event() -> str:
    items = "\n\n".join(
        f"#### **Activity {n}**\n\n**{n}am - {n + 1}pm \\| Hall {n}**\n Join us for activity {n}, "
        + "a long description of what happens there. " * 6
        for n in range(1, 9)
    )
    calendar = "Saturday%2C+November+28%2C+2026+free+location+29" * 40
    return (
        "# Lanterns at Dusk\n\n### Saturday, November 28, 2026 11:00am - 6:00pm\n\n"
        "## Holiday Activities\n\n#### **Free Photos with Santa**\n\n**11am - 4pm \\| Under the "
        "sign**\n Stop by for a free photo.\n\n"
        f"{items}\n\n- [Add to Quill Calendar](https://calendar.example.com/r?d={calendar})"
    )


def test_an_event_page_keeps_each_item_with_its_time_place_and_free() -> None:
    # The calendar URL repeats the query words. The activity lines carry the actual times.
    text = select(_event(), "time location free November 28 November 29", 30_000).text
    assert "Saturday, November 28, 2026 11:00am - 6:00pm" in text
    assert "**11am - 4pm \\| Under the sign**" in text and "**8am - 9pm \\| Hall 8**" in text
    assert "long description" not in text and "calendar.example.com" not in text
