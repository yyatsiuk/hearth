"""A listing keeps each item's name with its price or "free", date and time."""

from hearth.passage_blocks import blocks
from hearth.passage_column_runs import column_tables
from hearth.passages import select


def _schedule() -> str:
    dates = "\n\n".join(
        f"[Hamilton\n\nRichard Rodgers Theatre\n\nSat, Dec {n}, 2026\n\n7:00pm\n\n"
        f"from ${300 + n}.00](https://example.com/e/{n})"
        for n in range(1, 40)
    )
    return (
        "## Hamilton Event\n\nSat, Dec 5, 2026\n\n1:00pm\n\nRichard Rodgers Theatre\n\n"
        "Tickets from $544.00\n\nPricing by Section\n\nPERFORMANCE DATE\n\nPERFORMANCE TIME\n\n"
        "SECTION\n\nLOW PRICE\n\nHIGH PRICE\n\nSat, Dec 5, 2026\n\n1:00pm\n\nOrchestra\n\n"
        "$544.00\n\n$844.00\n\nSat, Dec 5, 2026\n\n1:00pm\n\nFront Mezzanine\n\n$544.00\n\n"
        f"$744.00\n\n## Hamilton Schedule\n\n{dates}"
    )


def test_column_labels_and_their_values_written_as_lines_are_read_as_a_table() -> None:
    # broadway.com, 2026-11-26: "SECTION / LOW PRICE / HIGH PRICE" and the prices below
    # them came back as four labels and one date ("12 of 840 words").
    page = column_tables(blocks(_schedule(), 30_000))
    table = next(b.text for b in page if b.kind == "table")
    assert table.splitlines()[0] == (
        "| PERFORMANCE DATE | PERFORMANCE TIME | SECTION | LOW PRICE | HIGH PRICE |"
    )
    assert "| Sat, Dec 5, 2026 | 1:00pm | Front Mezzanine | $544.00 | $744.00 |" in table


def test_a_question_naming_columns_of_a_small_table_gets_that_table() -> None:
    query = "[private text removed]"
    text = select(_schedule(), query, 30_000).text
    assert "| Sat, Dec 5, 2026 | 1:00pm | Orchestra | $544.00 | $844.00 |" in text
    assert len(text) < 1500
