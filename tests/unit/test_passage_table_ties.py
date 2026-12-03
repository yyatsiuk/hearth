"""An ambiguous row name keeps all of its peers within the reply budget."""

from hearth.answers.passages.select import select


def test_a_tied_row_name_keeps_a_small_table_and_all_ties_in_a_larger_table() -> None:
    header = "| Material | Count |\n| --- | --- |"
    tied = ["| Glaze (north) | 2 |", "| Glaze (east) | 3 |", "| Glaze (west) | 7 |"]
    other = [f"| Clay batch {n} | 12 |" for n in range(6)]
    table = "\n".join((header, tied[0], *other, *tied[1:]))
    assert table in select(table, "How many Glaze samples are there?", 500).text
    excerpt = select(table, "How many Glaze samples are there?", 135)
    assert all(row in excerpt.text for row in tied)
    assert excerpt.omitted_rows == len(other) and len(excerpt.text) <= 135


def test_one_complete_row_name_beats_the_same_short_name_in_other_rows() -> None:
    table = (
        "| Material | Count |\n| --- | --- |\n"
        "| Glaze (east) | 3 |\n| Glaze (west) | 7 |\n| Clay | 4 |"
    )
    excerpt = select(table, "How many samples of Glaze (west) are there?", 500)
    assert "Glaze (west)" in excerpt.text and "Glaze (east)" not in excerpt.text
    assert excerpt.omitted_rows == 2


def test_the_same_words_over_a_shorter_label_are_not_a_decisive_match() -> None:
    table = (
        "# Glaze orders\n\n| Finish | Count |\n| --- | --- |\n"
        "| Pine green matte north | 2 |\n| Pine green matte river north | 3 |\n| White | 4 |"
    )
    assert table in select(table, "Glaze orders for pine green matte", 1000).text


def test_a_small_table_keeps_all_groups_when_the_same_row_ties_in_both() -> None:
    table = (
        "| Finish | Monday | Tuesday |\n| --- | --- | --- |\n"
        "| Regional accounts | | |\n| Glaze | 10 | 12 |\n| Paint | 5 | 3 |\n"
        "| Commercial | | |\n| Glaze | 7 | 8 |\n| Paint | 9 | 6 |"
    )
    assert table in select(table, "How many Glaze samples are there?", 1000).text
