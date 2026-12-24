"""Names with some commas, every asked column, function words, gzipped files, unheld names."""

import gzip
from pathlib import Path

import httpx
import pytest

from hearth.config import Settings
from hearth.engine.direct.client import DirectClient
from hearth.engine.ladder import outcomes
from hearth.engine.router import Engine
from hearth.engine.table.scan import scan
from hearth.models import ScrapeOptions
from hearth.reading.focus import focused
from tests.support.engine_defaults import SchemeGate
from tests.unit.engine.test_table_alternatives import _INDIA, _RUSSIA, _USA, _values, table

__all__ = ["table"]  # the CSV and workbook fixture of the alternatives tests


@pytest.mark.parametrize(
    "query",
    [
        "India, Russian Federation, United States of America Wheat Production 2022",
        "India Russian Federation, United States of America Wheat Production 2022",
        "India, Russian Federation United States of America, Wheat Production 2022",
    ],
)
def test_names_with_only_some_commas_keep_every_named_row(table: Path, query: str) -> None:
    text = scan(table, query, 2400)
    assert "Rows: 3 matched" in text and "No row names" not in text
    assert _values(text) == {_INDIA, _RUSSIA, _USA}


def test_a_name_no_row_holds_is_said_beside_the_rows_that_match(table: Path) -> None:
    text = scan(table, "wheat production 2022 India Russia United States", 2400)
    assert "Rows: 2 matched" in text and _values(text) == {_INDIA, _USA}
    assert "No row names: Russia." in text


@pytest.mark.parametrize(
    "query",
    [
        # A capitalised word that matched, a function word and a word that asks.
        "Wheat Production 2022 India United States",
        "Which wheat production in 2022 for India and the United States",
    ],
)
def test_matched_words_and_function_words_are_not_called_unheld(table: Path, query: str) -> None:
    text = scan(table, query, 2400)
    assert _values(text) == {_INDIA, _USA} and "No row names" not in text


def _wide(path: Path, rows: list[tuple[str, str]]) -> Path:
    years = range(2014, 2024)
    header = "Area,Item,Element,Unit," + ",".join(f"Y{y},Y{y}F" for y in years)
    lines = [header]
    for area, item in rows:
        cells = ",".join(f"{base * 1000 + y},A" for base, y in enumerate(years, 1))
        lines.append(f'"{area}","{item}",Export quantity,t,{cells}')
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


@pytest.mark.parametrize("years", ["2015 2016 2017 2018 2019 2020 2021 2022", "Y2015 Y2016 "
                                   "Y2017 Y2018 Y2019 Y2020 Y2021 Y2022"])  # fmt: skip
def test_every_asked_year_column_is_a_line(tmp_path: Path, years: str) -> None:
    path = _wide(tmp_path / "trade.csv", [("Brazil", "Coffee, green"), ("Peru", "Coffee, green")])
    text = scan(path, f"Brazil Coffee, green Export quantity t {years}", 2400)
    assert "Each asked year column is a line." in text
    for n, year in enumerate(range(2015, 2023), 2):
        assert f"| t | {year} | {n * 1000 + year} |" in text
    assert "| 2014 |" not in text and "Peru" not in text


def _measures(path: Path, rows: int) -> Path:
    names = [f"rate_{n:02d}" for n in range(16)]
    lines = ["site,region,year," + ",".join(names)]
    lines += [
        f"Site {n},North,2022," + ",".join(f"{n}.{m}" for m in range(16)) for n in range(rows)
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_asked_columns_over_a_tables_width_come_as_lines_for_a_few_rows(tmp_path: Path) -> None:
    path = _measures(tmp_path / "rates.csv", 3)
    asked = " ".join(f"rate_{n:02d}" for n in range(14))
    text = scan(path, f"Site 1 {asked}", 2400)
    assert "Rows: 1 matched" in text and "Row 1:" in text
    assert all(f"rate_{n:02d}: 1.{n}" in text for n in range(14)) and "rate_15" not in text


def test_every_asked_column_is_shown_or_named(tmp_path: Path) -> None:
    path = _measures(tmp_path / "rates.csv", 20)
    asked = " ".join(f"rate_{n:02d}" for n in range(14))
    text = scan(path, f"North {asked}", 2400)
    assert "| rate_12 | rate_13 |" in text and "not shown" not in text
    wide = tmp_path / "wide.csv"
    names = [f"rate_{n:02d}" for n in range(60)]
    lines = [f"Site {i},North," + ",".join(f"{i}.{n}" for n in range(60)) for i in range(20)]
    wide.write_text("\n".join(["Site,Region," + ",".join(names), *lines]) + "\n", encoding="utf-8")
    short = scan(wide, "North " + " ".join(names[:50]), 900)  # no room for them all
    assert "Asked columns not shown, over the 12 a table holds:" in short
    assert "rate_49" in short.partition("not shown")[2].partition("\n")[0]


def test_two_asked_columns_keep_the_table_without_a_note(tmp_path: Path) -> None:
    text = scan(_measures(tmp_path / "rates.csv", 20), "Site 4 rate_02 rate_07", 2400)
    assert "| Site 4 | North | 2022 | 4.2 | 4.7 |" in text and "not shown" not in text


def _population(path: Path) -> Path:
    header = (
        'Index,Variant,"Region, subregion, country or area *",Location code,ISO3 Alpha-code,'
        'ISO2 Alpha-code,Year,"Total Population, as of 1 July (thousands)"'
    )
    lines, n = [header], 1
    places = [
        ("Nigeria", 566, "NGA", "NG"),
        ("American Samoa", 16, "ASM", "AS"),
        ("Bolivia (Plurinational State of)", 68, "BOL", "BO"),
    ]
    for place, code, iso3, iso2 in places:
        for year in (1999, 2000, 2010, 2020):
            lines.append(f'{n},Estimates,"{place}",{code},{iso3},{iso2},{year},{code}{year}.5')
            n += 1
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


@pytest.mark.parametrize("comma", ["", ","])
def test_a_function_word_does_not_match_a_code(tmp_path: Path, comma: str) -> None:
    path = _population(tmp_path / "wpp.csv")
    query = f"Nigeria 2000 2010 2020 Total Population{comma} as of 1 July (thousands)"
    text = scan(path, query, 2400)
    assert "Rows: 3 matched" in text and "ASM" not in text and "Bolivia" not in text
    assert all(f"| Nigeria | 566 | NGA | NG | {y} | 566{y}.5 |" in text for y in (2000, 2010, 2020))


def test_a_code_written_in_capitals_still_matches(tmp_path: Path) -> None:
    text = scan(_population(tmp_path / "wpp.csv"), "AS 2010", 2400)
    assert "| American Samoa | 16 | ASM | AS | 2010 | 162010.5 |" in text


def test_rows_matched_in_different_columns_share_one_heading(tmp_path: Path) -> None:
    text = scan(_population(tmp_path / "wpp.csv"), "NGA American Samoa 2010", 2400)
    lines = text.splitlines()
    headings = [line for line in lines if line.startswith("| Index |")]
    rows = [line for line in lines if line.startswith("| ") and line not in headings]
    assert len(headings) == 1 and len(rows) == 2
    assert all(row.count(" | ") == headings[0].count(" | ") for row in rows)


async def test_a_gzipped_csv_is_read_like_a_zipped_one(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("hearth.engine.direct.client.TEXT_CAP", 1024)
    url = "https://population.example/CSV_FILES/TotalPopulationBySex.csv.gz"
    rows = ["LocID,Location,Variant,Time,PopTotal"]
    rows += [f"{n},Place {n},Medium,{y},{n}.{y}" for n in range(60) for y in (2000, 2010)]
    rows += [f"566,Nigeria,Medium,{y},{y}.494" for y in (1999, 2000, 2010, 2020)]
    body = gzip.compress("\n".join(rows).encode())
    response = httpx.Response(200, content=body, headers={"content-type": "application/x-gzip"})
    gate = SchemeGate()
    engine = Engine(
        Settings(),
        gate=gate,
        direct=DirectClient(gate, transport=httpx.MockTransport(lambda r: response)),
    )
    try:
        with focused("Nigeria 2000 2010 2020 PopTotal", 2400):
            doc = await engine.scrape(url, ScrapeOptions(fallback=False))
    finally:
        await engine.close()
    assert doc.ok and "GZIP" in doc.markdown and "Rows: 3 matched" in doc.markdown
    assert all(f"| {y} | {y}.494 |" in doc.markdown for y in (2000, 2010, 2020))


def test_a_size_refusal_is_never_called_network() -> None:
    error = "Browser response exceeds size cap of 5242880 bytes: the file is 16.2 MiB"
    refused = outcomes.error("https://population.example/files/data.bin", error)
    assert refused.block is not None and refused.block.kind == "size_limit"
    assert "network" not in refused.block.suggestion
    # A failure that is about the network keeps its name.
    reset = outcomes.error("https://population.example/files/data.bin", "Connection reset")
    assert reset.block is not None and reset.block.kind == "refused"
