"""A condition the question states holds in a read and in a save; a failed one is said as it is."""

import json
from pathlib import Path

import pytest

from hearth.engine.table.export import export_rows
from hearth.engine.table.saved import saved_summary
from hearth.engine.table.scan import scan

_CITIES = "City,Rank,State,Count\nDenver,1,CO,18\nBoston,2,MA,24\nSeattle,3,WA,42\n"


@pytest.fixture
def cities(tmp_path: Path) -> Path:
    path = tmp_path / "cities.csv"
    path.write_text(_CITIES, encoding="utf-8")
    return path


def _saved(path: Path, query: str, tmp_path: Path) -> tuple[dict[str, object], str]:
    """The counts a save reports, and what it wrote."""
    target = tmp_path / "saved.csv"
    counts = json.loads(export_rows(path, query, "utf-8", None, str(target), "csv"))
    return counts, target.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "query",
    [
        "Rank is 50 State MA",
        "Rank = 50 State MA",
        "Rank: 50 State MA",
        "Rank equals 50 State MA",
        "Rank 50 State MA",
        "50 in column Rank State MA",
    ],
)
def test_a_stated_comparison_no_row_satisfies_is_never_relaxed_into_a_match(
    cities: Path, tmp_path: Path, query: str
) -> None:
    text = scan(cities, query, 2400)
    assert "Rows: 0 matched" in text and "Boston" not in text, text
    assert "No row has Rank 50." in text and "read as row values" not in text
    counts, written = _saved(cities, query, tmp_path)
    assert counts["rows"] == 0 and counts["matched"] == 0 and written == ""
    # What the reply said inline, the save's reply says too.
    assert counts["notes"] == ["No row has Rank 50."]
    assert "No row has Rank 50." in saved_summary(counts)


def test_the_same_query_with_a_rank_a_row_holds_matches_in_a_read_and_a_save(
    cities: Path, tmp_path: Path
) -> None:
    for query in ("Rank is 2 State MA", "Rank 2 State MA"):
        text = scan(cities, query, 2400)
        assert "Rows: 1 matched" in text and "Boston" in text and "No row has" not in text
        counts, written = _saved(cities, query, tmp_path)
        assert counts["matched"] == 1 and counts["notes"] == []
        assert written.splitlines() == ["City,Rank,State,Count", "Boston,2,MA,24"]


@pytest.mark.parametrize("query", ["City is Denver State is MA", "City Denver State MA"])
def test_a_combination_no_row_satisfies_is_not_reported_as_two_missing_names(
    cities: Path, tmp_path: Path, query: str
) -> None:
    text = scan(cities, query, 2400)
    assert "Rows: 0 matched" in text
    assert "No row satisfies both City Denver and State MA." in text
    assert "No row names" not in text and "No row has" not in text
    # Each condition alone still finds its row.
    assert "Denver" in scan(cities, "City is Denver", 2400)
    assert "Boston" in scan(cities, "State is MA", 2400)
    counts, _ = _saved(cities, query, tmp_path)
    assert counts["notes"] == ["No row satisfies both City Denver and State MA."]


def test_three_conditions_that_fail_together_are_listed(cities: Path) -> None:
    text = scan(cities, "City is Denver State is MA Rank is 3", 2400)
    assert "No row satisfies all of City Denver, State MA and Rank 3." in text


def test_a_condition_with_a_value_no_row_has_is_said_once(cities: Path) -> None:
    text = scan(cities, "City is Atlantis", 2400)
    assert "Rows: 0 matched" in text and "No row has City Atlantis." in text
    assert "No row names" not in text and "satisfies" not in text
    # A name the question lists beside others is still reported when it is the one missing.
    text = scan(cities, "Denver, Atlantis", 2400)
    assert "Denver" in text and "No row names: Atlantis." in text


def test_a_missing_name_is_said_in_a_save_too(cities: Path, tmp_path: Path) -> None:
    counts, written = _saved(cities, "Denver, Atlantis", tmp_path)
    assert counts["rows"] == 1 and "Denver" in written
    assert counts["notes"] == ["No row names: Atlantis."]
    assert "No row names: Atlantis." in saved_summary(counts)


@pytest.fixture
def crops(tmp_path: Path) -> Path:
    path = tmp_path / "crops.csv"
    path.write_text(
        "Area,Item,Production\nIndia,Wheat,107\nIndia,Rice,129\nFrance,Wheat,35\n",
        encoding="utf-8",
    )
    return path


def test_a_year_after_a_measure_is_a_period_not_a_comparison(crops: Path, tmp_path: Path) -> None:
    # The file carries no years, so the 2020 is read as a word; the reply says so, in a save too.
    query = "India Wheat Production 2020"
    text = scan(crops, query, 2400)
    assert "Rows: 1 matched" in text and "| India | Wheat | 107 |" in text
    note = "No row has Production 2020; its words were read as row values."
    assert note in text
    counts, written = _saved(crops, query, tmp_path)
    assert counts["matched"] == 1 and counts["notes"] == [note]
    assert written.splitlines()[-1] == "India,Wheat,107"
    assert note in saved_summary(counts)


def test_words_a_row_holds_are_read_as_row_values_without_a_note(
    tmp_path: Path,
) -> None:
    path = tmp_path / "counts.csv"
    path.write_text("Road,County,Trucks\nAlder,QZ,1940\nBirch,QY,6120\n", encoding="utf-8")
    text = scan(path, "Trucks QZ", 2400)
    assert "Rows: 1 matched" in text and "Alder" in text and "read as row values" not in text


def test_a_text_value_after_a_text_column_still_reads_as_words_when_a_row_holds_it(
    tmp_path: Path,
) -> None:
    path = tmp_path / "crops.csv"
    path.write_text(
        "Area,Item,Element,Year,Value\n"
        "India,Wheat,Production,2022,107742070\n"
        "India,Wheat,Area harvested,2022,31125000\n",
        encoding="utf-8",
    )
    text = scan(path, "India Wheat Area harvested 2022 Value", 2400)
    assert "Rows: 1 matched" in text and "| 31125000 |" in text


@pytest.fixture
def identifiers(tmp_path: Path) -> Path:
    path = tmp_path / "ids.csv"
    path.write_text(
        "ID,Name,Amount\n9007199254740992,Alpha,1\n9007199254740994,Gamma,80\n",
        encoding="utf-8",
    )
    return path


def test_sixteen_digit_identifiers_are_compared_exactly(identifiers: Path, tmp_path: Path) -> None:
    # 9007199254740993 is not a double: as one it became 9007199254740992.
    text = scan(identifiers, "ID 9007199254740993", 2400)
    assert "Rows: 0 matched" in text and "Alpha" not in text
    assert "No row has ID 9007199254740993." in text
    counts, written = _saved(identifiers, "ID 9007199254740993", tmp_path)
    assert counts["rows"] == 0 and counts["matched"] == 0 and written == ""
    for number, name in (("9007199254740992", "Alpha"), ("9007199254740994", "Gamma")):
        text = scan(identifiers, f"ID {number}", 2400)
        assert "Rows: 1 matched" in text and name in text


def test_two_identifiers_that_differ_in_the_last_digit_are_two_rows(tmp_path: Path) -> None:
    path = tmp_path / "ids.csv"
    path.write_text("ID,Name\n9007199254740992,Alpha\n9007199254740993,Beta\n", encoding="utf-8")
    text = scan(path, "ID 9007199254740993", 2400)
    assert "Rows: 1 matched" in text and "Beta" in text and "Alpha" not in text
    text = scan(path, "ID 9007199254740992", 2400)
    assert "Rows: 1 matched" in text and "Alpha" in text and "Beta" not in text


def test_an_identifier_with_leading_zeros_or_a_decimal_point_is_the_same_number(
    tmp_path: Path,
) -> None:
    path = tmp_path / "routes.csv"
    path.write_text("RTE,Name\n084,Alder\n205,Birch\n", encoding="utf-8")
    for query in ("RTE 84", "RTE 084", "RTE 84.0", "RTE is 84.00"):
        text = scan(path, query, 2400)
        assert "Rows: 1 matched" in text and "Alder" in text, query


def test_an_ordinal_is_compared_exactly(tmp_path: Path) -> None:
    path = tmp_path / "ranks.csv"
    path.write_text("Rank,Name\n9007199254740992,Alpha\n", encoding="utf-8")
    assert "Rows: 0 matched" in scan(path, "Rank 9007199254740993th", 2400)


def test_alternatives_on_one_column_are_one_condition_in_the_combination(cities: Path) -> None:
    text = scan(cities, "Rank 1 2 State WA", 2400)
    assert "No row satisfies both Rank 1 2 and State WA." in text
    text = scan(cities, "Rank 1 or Rank 2 and State WA", 2400)
    assert "No row satisfies both (Rank 1 or Rank 2) and State WA." in text
