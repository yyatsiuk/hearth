"""Row keys, partial names and column discovery in focused reads."""

from pathlib import Path

import pytest
from openpyxl import Workbook

from hearth.engine.table.scan import scan


@pytest.fixture
def series(tmp_path: Path) -> Path:
    path = tmp_path / "readings.csv"
    path.write_text(
        "REGION_NAME,ABBREVIATION,AREA_NAME,AREA_CODE,STUDYYEAR,"
        "COUNT_A,OFFSET,RATEBto5,RATE36to41,FREQUENCY\n"
        "Northland,NL,Amber Vale District,6081,2012,11,17,300,200,99\n"
        "Northland,NL,Amber Vale District,6081,2015,11,9,300,200,99\n"
        "Northland,NL,Amber Vale District,6081,2022,11,9,554.56,410.14,99\n"
        "Northland,NL,Cedar Ridge District,6085,2022,36,5,111.11,148.03,88\n"
        "Southland,SL,Amber Vale District,9001,2022,3,4,99,98,77\n",
        encoding="utf-8",
    )
    return path


def test_partial_name_beats_an_incidental_numeric_measure(series: Path) -> None:
    text = scan(series, "Amber Vale Northland 2022 RATE36 36 to 41 months median", 2400)
    assert "1 matched" in text and "410.14" in text and "148.03" not in text
    assert "Amber Vale District" in text and "6081" in text and "RATE36to41" in text


def test_punctuated_year_keeps_both_identifiable_rows(series: Path) -> None:
    text = scan(
        series,
        "AREA_NAME is Amber Vale District and STUDYYEAR 2022; columns all median 12 to 17 months",
        2400,
    )
    assert "2 matched" in text and "6081" in text and "9001" in text
    assert "2012" not in text and "2015" not in text and "2022" in text


def test_described_measure_shows_the_row_with_every_source_column(series: Path) -> None:
    # One matched row shows all its columns, so no second call has to name one.
    text = scan(
        series, "Amber Vale District NL 2022 row, columns for 0-5 months median weekly price", 2400
    )
    assert "1 matched" in text and "No measure column named" not in text
    assert "RATEBto5" in text and "RATE36to41" in text and "FREQUENCY" in text
    assert "| Northland | NL | Amber Vale District | 6081 | 2022 | 11 | 9 | 554.56 |" in text


def test_numeric_measure_alone_does_not_select_a_row(series: Path) -> None:
    assert "0 matched" in scan(series, "36 RATE36to41", 300)


def test_exact_label_breaks_a_tie_between_whole_word_matches(tmp_path: Path) -> None:
    path = tmp_path / "stations.csv"
    path.write_text("station,temperature\nPine Point Heights,32\nPine Point,25\n", encoding="utf-8")
    text = scan(path, "Pine Point temperature", 350)
    assert "1 matched" in text and "| Pine Point | 25 |" in text


def test_wide_catalog_counts_omitted_columns_and_keeps_the_row(tmp_path: Path) -> None:
    path = tmp_path / "wide.csv"
    names = [f"measure_{i}" for i in range(60)]
    path.write_text(
        "site," + ",".join(names) + "\nBirch," + ",".join(["1"] * len(names)) + "\n",
        encoding="utf-8",
    )
    text = scan(path, "Birch", 320)
    listed, _, rest = text.partition("Columns: ")[2].partition(" (")
    shown = [name for name in listed.split(", ") if name in names]
    assert len(text) <= 320 and "| Birch |" in text
    assert 0 < len(shown) < len(names) and rest == f"{len(names) - len(shown)} more omitted)"


def test_matching_label_after_a_measure_remains_visible(tmp_path: Path) -> None:
    path = tmp_path / "measurements.csv"
    path.write_text("sensor_id,reading,station\n58,23.7,Pine Point Heights\n", encoding="utf-8")
    text = scan(path, "Pine Point reading", 300)
    assert "| 58 | 23.7 | Pine Point Heights |" in text


def test_column_name_alone_shows_first_rows_without_scanning_the_file(tmp_path: Path) -> None:
    path = tmp_path / "long.csv"
    path.write_text("site,rate\n" + "".join(f"S{i},{i}\n" for i in range(500)), encoding="utf-8")
    text = scan(path, "rate", 600)
    assert "first 12 shown" in text and "Add row values" in text
    assert "| S0 | 0 |" in text and "S499" not in text


def test_unlabelled_legacy_csv_keeps_padded_keys_and_adjacent_place_names(tmp_path: Path) -> None:
    path = tmp_path / "places.csv"
    path.write_bytes(
        "level,zone,area,district,territory,place,volume\n"
        "001,4,03,000,Mesa,Mesa,81\n"
        "002,4,03,017,Mesa,Peña District,42\n".encode("cp1252")
    )
    lookup = scan(path, "Peña District", 500)
    assert "| 002 | 4 | 03 | 017 | Mesa | Peña District | 42 |" in lookup
    assert "Columns: volume" not in lookup
    assert "| 002 | 4 | 03 | 017 | Mesa | Peña District | 42 |" in scan(
        path, "03 017 Peña District volume", 500
    )


def test_column_only_query_with_a_name_also_found_in_data_shows_first_rows(tmp_path: Path) -> None:
    path = tmp_path / "results.csv"
    path.write_text("site,score\nOther,5\nScore,7\n", encoding="utf-8")
    assert "| Other | 5 |" in scan(path, "score", 500)


def test_padded_code_keeps_preceding_context_out_of_numeric_matches(tmp_path: Path) -> None:
    path = tmp_path / "branches.csv"
    path.write_text(
        "count,branch_code,site,total\n5,001,Hill,42\n17,002,Bay,84\n", encoding="utf-8"
    )
    assert "0 matched" in scan(path, "17 total", 500)


def test_workbook_column_takes_precedence_over_a_word_in_another_sheet(tmp_path: Path) -> None:
    path = tmp_path / "scores.xlsx"
    workbook = Workbook()
    legend = workbook.active
    legend.append(["section", "description"])
    legend.append(["score", "how to read the chart"])
    results = workbook.create_sheet("Results")
    results.append(["name", "score"])
    results.append(["Elm", 94])
    workbook.save(path)
    reply = scan(path, "score", 400)
    assert "Results" in reply and "| Elm | 94 |" in reply and "chart" not in reply


def test_a_scan_out_of_time_returns_what_it_found_and_says_so(series: Path) -> None:
    text = scan(series, "2022 RATEBto5", 600, budget_s=0)
    assert "stopped at the time limit" in text and "Add a row label" in text
    assert "matched so far" in text and "omitted" not in text
    assert "3 matched" in scan(series, "2022 RATEBto5", 600)


_PLACES = (
    "SUMLEV,STATE,PLACE,NAME,STNAME,POPESTIMATE2024,POPESTIMATE2025\n"
    "040,48,00000,Texas,Texas,31000000,31500000\n"
    "162,48,05000,Austin city,Texas,990000,1002632\n"
    "162,48,19000,Dallas city,Texas,1300000,1310000\n"
    "162,48,65000,San Antonio city,Texas,1534063,1548422\n"
    "162,06,68000,San Jose city,California,987831,989814\n"
    "157,06,68000,San Jose city,California,987831,989814\n"
    "040,06,00000,California,California,39000000,39100000\n"
)


@pytest.mark.parametrize(
    "query",
    [
        "NAME Austin city, NAME San Jose city, POPESTIMATE2025, STNAME",
        "Austin city Texas, San Jose city California, POPESTIMATE2025",
    ],
)
def test_each_key_a_question_names_returns_its_rows(tmp_path: Path, query: str) -> None:
    # The name with more words used to win alone: San Jose twice, Austin never.
    path = tmp_path / "places.csv"
    path.write_text(_PLACES, encoding="utf-8")
    text = scan(path, query, 2400)
    rows = [line for line in text.splitlines() if " city |" in line]
    assert "Rows: 3 matched" in text and len(rows) == 3
    assert "Austin city" in rows[0] and "1002632" in rows[0]
    assert all("San Jose city" in row and "989814" in row for row in rows[1:])
    # Neither Dallas ("city", "Texas") nor San Antonio ("San", "city", "Texas") is a named key.
    assert "Dallas" not in text and "San Antonio" not in text and "| 040 |" not in text


def test_a_named_key_without_a_row_is_said_to_have_none(tmp_path: Path) -> None:
    path = tmp_path / "places.csv"
    path.write_text(_PLACES, encoding="utf-8")
    text = scan(path, "Austin city, Fresno city, POPESTIMATE2025", 2400)
    assert "1002632" in text and "No row names: Fresno." in text


def test_few_matched_rows_show_every_column_without_a_second_call(tmp_path: Path) -> None:
    path = tmp_path / "rates.csv"
    path.write_text(
        "County,Location,Location code,Local rate,State rate,Combined sales tax\n"
        "King,Seattle,1726,.0405,.0650,.1055\n"
        "King,Bellevue,1704,.0360,.0650,.1010\n"
        + "".join(f"Pierce,Town {i},27{i:02d},.0300,.0650,.0950\n" for i in range(9)),
        encoding="utf-8",
    )
    text = scan(path, "Seattle", 2400)
    assert "| King | Seattle | 1726 | .0405 | .0650 | .1055 |" in text
    assert "No measure column named" not in text
    # So do many rows, side by side, while the reply holds them.
    many = scan(path, "Pierce", 2400)
    assert "9 matched" in many and "| Pierce | Town 8 | 2708 | .0300 | .0650 | .0950 |" in many
