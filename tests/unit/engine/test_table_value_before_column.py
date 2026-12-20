"""A value written before its column, or joined to it by a linking word, binds to it."""

import re
from pathlib import Path

import pytest

from hearth.engine.table.scan import scan

_PLACES = ["Alder Falls", "Birchmoor", "Cedarton", "Dunmere", "Elmwood", "Fernhill", "Glenport"]


@pytest.fixture
def ranked(tmp_path: Path) -> Path:
    """A ranked list: 60 invented places, one rank each, and one base figure equal to 70."""
    lines = ["Rank,Place,Base,Estimate"]
    for n in range(1, 61):
        base = 70 if n == 58 else 9000 - 10 * n
        lines.append(f"{n},{_PLACES[n % len(_PLACES)]} city (No. {n}),{base},{base + 7}")
    path = tmp_path / "ranked.csv"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _ranks(text: str) -> list[str]:
    return re.findall(r"^\| (\d+) \|", text, re.M)


@pytest.mark.parametrize(
    "query",
    [
        "Rank 50",
        "Rank = 50",
        "Rank: 50",
        "Rank is 50",
        "where Rank is 50",
        "row where Rank is 50",
        "Rank equals 50",
        "Rank is equal to 50",
        "50 in column Rank",
        "50 in the column Rank",
        "50 in Rank",
        "50 in the Rank column",
        "50 Rank",
        "50th Rank",
        "50th Rank Place",
        "Rank 50th",
    ],
)
def test_a_value_before_or_linked_to_its_column_finds_the_row(ranked: Path, query: str) -> None:
    text = scan(ranked, query, 2400)
    assert "Rows: 1 matched" in text and _ranks(text) == ["50"]
    assert "No row has" not in text


def test_a_run_of_numbers_before_the_column_is_alternatives(ranked: Path) -> None:
    for query in ("48 49 50 Rank", "48 49 50 in column Rank", "Rank 48 49 50"):
        text = scan(ranked, query, 2400)
        assert "Rows: 3 matched" in text and sorted(_ranks(text)) == ["48", "49", "50"], query


def test_a_value_before_a_column_still_selects_the_rows_beside_it(ranked: Path) -> None:
    text = scan(ranked, "50 Rank Place", 2400)
    assert _ranks(text) == ["50"] and "| Place |" in text


def test_a_value_already_taken_by_a_column_is_not_used_again(tmp_path: Path) -> None:
    path = tmp_path / "crops.csv"
    path.write_text(
        "Year,Rank,Place\n2000,1,Alder\n2000,2,Birch\n2001,1,Cedar\n2001,3,Dunmere\n",
        encoding="utf-8",
    )
    # 2000 belongs to Year; Rank has no value of its own and must not bind 2000.
    text = scan(path, "Year 2000 Rank", 2400)
    assert "Rows: 2 matched" in text and "No row has" not in text
    assert "Alder" in text and "Birch" in text and "Cedar" not in text
    # The value after a name keeps it: 2000 is Year's, 1 is Rank's.
    text = scan(path, "Year 2000 Rank 1", 2400)
    assert "Rows: 1 matched" in text and "Alder" in text


def test_words_before_a_column_name_stay_row_words(tmp_path: Path) -> None:
    path = tmp_path / "crops.csv"
    path.write_text(
        "Area,Item,Production\nIndia,Wheat,107\nIndia,Rice,129\nFrance,Wheat,35\n",
        encoding="utf-8",
    )
    for query in ("India Wheat Production", "India Wheat Production 2020"):
        text = scan(path, query, 2400)
        assert "Rows: 1 matched" in text and "| India | Wheat | 107 |" in text, query
        assert "No row has" not in text.replace("No row has Production 2020", "")


def test_a_word_before_an_explicit_column_link_binds_to_the_column(tmp_path: Path) -> None:
    path = tmp_path / "crops.csv"
    path.write_text(
        "Area,Item,Production\nWheat Belt,Barley,12\nIndia,Wheat,107\nFrance,Wheat,35\n",
        encoding="utf-8",
    )
    # "Wheat Belt" holds the word too; only an Item that is Wheat answers.
    for query in ("Wheat in column Item", "Wheat in the Item column", "Wheat in the column Item"):
        text = scan(path, query, 2400)
        assert "Rows: 2 matched" in text and "Barley" not in text, query


def test_a_value_no_row_holds_says_so_even_when_another_column_has_it(ranked: Path) -> None:
    # 70 is a Base figure, not a rank: the reply must not be a bare "0 matched".
    for query in ("Rank 70", "70 in column Rank", "70 in Rank"):
        text = scan(ranked, query, 2400)
        assert "Rows: 0 matched" in text, query
        # A stated comparison is not read as words: no row has it, and the reply says that.
        assert "No row has Rank 70." in text and "read as row values" not in text, query
    # A bare number before a column is a candidate: its words are read as row values.
    text = scan(ranked, "70 Rank", 2400)
    assert "Rows: 0 matched" in text
    assert "No row has Rank 70; its words were read as row values." in text


def test_a_number_before_a_column_never_replaces_an_answer_found_without_it(
    tmp_path: Path,
) -> None:
    path = tmp_path / "counts.csv"
    path.write_text(
        "Place,Year,Population\nAlder,2019,5000\nAlder,2020,5100\nBirch,2020,6100\nCedar,2021,2020\n",
        encoding="utf-8",
    )
    # 2020 selects the year; Cedar's population happens to equal it and must not take over.
    text = scan(path, "2020 Population", 2400)
    assert "Rows: 2 matched" in text and "5100" in text and "6100" in text and "Cedar" not in text


def test_a_loose_row_word_beside_the_number_keeps_its_rows(ranked: Path) -> None:
    # Rows found without the number keep their answer: the number does not reach back and
    # change what already works.
    text = scan(ranked, "Alder 50 Rank", 2400)
    assert text.count("Alder Falls") >= 5


def test_an_ordinal_still_matches_the_text_that_holds_it(tmp_path: Path) -> None:
    path = tmp_path / "streets.csv"
    path.write_text("Street,Length\n50th Avenue,12\nElm Road,7\n", encoding="utf-8")
    text = scan(path, "Street 50th", 2400)
    assert "Rows: 1 matched" in text and "50th Avenue" in text


def test_a_value_whose_column_before_it_holds_none_goes_to_the_column_after_it(
    ranked: Path,
) -> None:
    # Place 50 binds first and no place is 50; read as words it finds nothing, so 50 is Rank's.
    text = scan(ranked, "Place 50 Rank", 2400)
    assert "Rows: 1 matched" in text and _ranks(text) == ["50"]
