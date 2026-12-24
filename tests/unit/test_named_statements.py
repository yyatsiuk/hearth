"""A question that writes a table's own title, or a row of a table already shown."""

from hearth.answers.passages.select import select

_YEARS = (
    "|  | Year ended May 31, / 2023 | Year ended May 31, / 2022 | Year ended May 31, / 2021 |\n"
)
_RULE = "| --- | --- | --- | --- |\n"
_PROSE = "The mill reviews its accounts with the growers every spring. " * 12


def _statement(title: str, labels: list[str], start: int) -> str:
    rows = "".join(
        f"| {label} | {start + n}.2300 | {start + n}.22 | {start + n}.21 |\n"
        for n, label in enumerate(labels)
    )
    return f"{title}\n\n(In thousands)\n\n{_YEARS}{_RULE}{rows}\n{_PROSE}\n\n"


_MILLING = [
    "Total grain sales", "Seed costs", "Freight costs", "Storage costs", "Mill costs",
    "Surplus from milling", "Rent received", "Net surplus",
    "Net surplus attributable to member growers",
]  # fmt: skip
_OTHER = [
    "Net surplus",
    "Gain on land held",
    "Gain on seed held",
    "Gain on tools held",
    "Total wider surplus",
]
_CASH = ["Net surplus", *(f"Movement in account {n} of the mill" for n in range(26))]


def _report() -> str:
    return (
        "# Annual report\n\n"
        + _statement("COMBINED STATEMENTS OF MILLING", _MILLING, 100)
        + _statement("COMBINED STATEMENTS OF WIDER SURPLUS", _OTHER, 200)
        + _statement("COMBINED STATEMENTS OF CASH", _CASH, 300)
        + (_PROSE + "\n\n") * 8
    )


def _whole_years(text: str) -> bool:
    headers = [line for line in text.splitlines() if line.startswith("|  | Year ended")]
    return bool(headers) and all("2023" in h and "2022" in h and "2021" in h for h in headers)


def test_a_statement_named_by_its_title_is_shown_whole_with_every_year() -> None:
    query = "Combined Statements of Milling total sales surplus from milling"
    text = select(_report(), query, 2600).text
    assert "| Surplus from milling | 105.2300 | 105.22 | 105.21 |" in text
    assert "| Rent received | 106.2300 | 106.22 | 106.21 |" in text
    assert _whole_years(text)


def test_a_title_above_two_asides_is_shown_with_its_statement() -> None:
    page = _report().replace("(In thousands)\n", "(In thousands)\n\n(unaudited)\n")
    text = select(page, "total grain sales, net surplus", 1500).text
    assert "COMBINED STATEMENTS OF MILLING\n\n(In thousands)\n\n(unaudited)" in text


def test_a_row_named_beside_another_statement_brings_its_own() -> None:
    query = "Combined Statements of Wider Surplus total sales surplus from milling 2023"
    text = select(_report(), query, 2600).text
    assert "| Total wider surplus | 204.2300 |" in text
    assert "| Surplus from milling | 105.2300 |" in text and _whole_years(text)


def test_each_row_the_question_writes_is_shown_from_a_table_already_there() -> None:
    query = "total grain sales net surplus attributable to member growers"
    text = select(_report(), query, 1500).text
    assert "| Total grain sales | 100.2300 |" in text and "| Net surplus | 107.2300 |" in text
    assert "| Net surplus attributable to member growers | 108.2300 |" in text


def test_the_rows_follow_the_note_that_matched_in_an_unaligned_pdf_table() -> None:
    def table(number: str, title: str, first: int) -> str:
        rows = "  \n".join(f"Crop {chr(65 + n)} {first + n} {n}.5" for n in range(12))
        return (
            f"## Table {number} {title}\n\nCrop Loads Share  \nColumns could not be aligned.  \n"
            f"{rows}\n\nThis table counts only growers in the district and shows the percentage of "
            f"loads by farm, refused or not, that came from the {number} mill.\n\n"
        )

    page = (
        f"# Harvest report\n\n{_PROSE}\n\n"
        + table("1.1", "Loads refused by crop", 200)
        + table("1.2", "Loads accepted by crop", 500)
        + (_PROSE + "\n\n") * 12
    )
    text = select(page, "percentage of loads refused by farm from the district", 3000).text
    assert "Crop C 202 2.5" in text and "Crop L 211 11.5" in text
    assert "## Table 1.2 Loads accepted by crop" in text  # the other match keeps its room


def test_a_table_number_is_not_a_value_to_look_a_row_up_by() -> None:
    page = (
        "# Harvest report\n\n## Table 1.2 Loads by crop\n\nLoads by crop, all growers.\n\n"
        + _PROSE * 6
        + "\n\n## Growers by town\n\n| Town | Loads | Share |\n| --- | --- | --- |\n"
        + "| Ashby | 52 | 1.2 |\n| Corley | 60 | 3.4 |\n\n"
        + _PROSE * 6
    )
    text = select(page, "Table 1.2 loads by crop", 2000).text
    assert "Loads by crop, all growers." in text
