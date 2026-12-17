"""A label row with empty cells and the rows it labels are read as one answer."""

from hearth.answers.passages.blocks import blocks, table_passages
from hearth.answers.passages.select import select

_FILL = "The harbour town trades in cloth, salt and timber along the river. " * 80

_INFOBOX = """| Field | Value |
| --- | --- |
| Country | Freedonia |
| Area |  |
| • Total | 12.5 km2 |
| • Municipality and town | 3.1 km2 |
| Elevation | 1,430 m |
| Population (2018 census) |  |
| • Total | 31,200 |
| • Municipality and town | 24,693 |
| • Density | 2,496/km2 |
| Time zone | UTC-5 |
| Postal code | 12345 |"""

_HOURS = """| Day | Hours |
| --- | --- |
| Summer (June to August) |  |
| Monday to Friday | 9:00-19:00 |
| Saturday | 10:00-18:00 |
| Winter (September to May) |  |
| Monday to Friday | 10:00-16:00 |
| Saturday | closed |"""


def _page(table: str) -> str:
    return f"# Quillport\n\n{_FILL}\n\n## Facts\n\n{table}\n\n## History\n\n{_FILL}"


def test_a_label_row_brings_the_rows_under_it() -> None:
    text = select(_page(_INFOBOX), "population 2018 census", 4600).text
    for value in ("31,200", "24,693", "2,496/km2"):
        assert value in text
    # The rows after the last sub-item are other facts, and the other group is not asked for.
    assert "Time zone" not in text and "12.5 km2" not in text


def test_a_value_row_brings_the_label_row_it_stands_under() -> None:
    text = select(_page(_INFOBOX), "density", 4600).text
    assert "| Population (2018 census) |  |" in text and "2,496/km2" in text
    assert "Area" not in text
    # The same sub-item name stands under two labels; the asked label picks the right one.
    text = select(_page(_INFOBOX), "population municipality and town", 4600).text
    assert "| Population (2018 census) |  |" in text and "24,693" in text
    assert "3.1 km2" not in text


def test_unmarked_sub_rows_run_to_the_next_label_row() -> None:
    text = select(_page(_HOURS), "winter opening hours", 4600).text
    assert "| Winter (September to May) |  |" in text
    assert "10:00-16:00" in text and "closed" in text
    assert "9:00-19:00" not in text


def test_an_oversized_table_cuts_a_label_row_with_its_bullet_rows() -> None:
    filler = "\n".join(f"| Extra {i} | value {i} |" for i in range(60))
    units = list(table_passages(blocks(_page(f"{_INFOBOX}\n{filler}"), 4600), 1000))
    cut = [b.text for unit in units for b in unit if "Population (2018 census)" in b.text]
    assert len(cut) == 1
    assert "31,200" in cut[0] and "24,693" in cut[0] and "2,496/km2" in cut[0]
    assert "Time zone" not in cut[0]


def test_a_row_with_a_missing_value_does_not_claim_its_neighbours() -> None:
    tasks = """| Task | Owner |
| --- | --- |
| Paint fence |  |
| Fix gate | Ann |
| Mow lawn |  |
| Trim hedge | Bo |
| Clean gutter |  |
| Sweep yard | Cy |"""
    assert "Ann" not in select(_page(tasks), "paint fence", 4600).text
    assert "Mow lawn" not in select(_page(tasks), "trim hedge owner", 4600).text
