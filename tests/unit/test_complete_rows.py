"""A question about a whole list gets every row of it, not the few rows a word match picked."""

from hearth.answers.passages.select import select

NOTES = "Observers logged the event from the coast and closed the harbor road for three days. "


def _events(count: int, *, title: str = "Large events", notes: str = NOTES * 2) -> str:
    rows = [
        f"| {3 + n % 3} | [Site {n}](https://example.com/s/{n}) | Region {n % 5} | {1990 + n} "
        f"| {10 + n} | {notes}|"
        for n in range(1, count + 1)
    ]
    head = (
        "| Class | Site | Region | Year | Height (km) | Notes |\n"
        "| --- | --- | --- | --- | --- | --- |"
    )
    return f"## {title}\n\n{head}\n" + "\n".join(rows)


def _page(*sections: str) -> str:
    return "# Events\n\nA list of events.\n\n" + "\n\n".join(sections) + "\n\n## About\n\nEnd."


def test_a_question_about_a_column_gets_every_row_without_the_prose_column() -> None:
    source = _page(_events(30))
    assert len(source) > 6000

    text = select(source, "events with height km 30 40 55", 3000).text

    assert all(f"| {10 + n} |" in text for n in range(1, 31))
    assert all(f"| Site {n} |" in text for n in range(1, 31))
    assert "closed the harbor road" not in text
    assert "All 30 rows shown; columns left out: Notes" in text
    assert len(text) <= 3000

    # A question that names the prose column keeps it, and one that names a row gets that row.
    assert "closed the harbor road" in select(source, "events notes harbor road", 9000).text
    one = select(source, "Site 17 height", 3000).text
    assert "Site 17]" in one and "All 30 rows shown" not in one


def test_a_linked_cell_reads_as_plain_text() -> None:
    rows = [
        f"| {3 + n % 3} | [Site {n}](https://example.com/wiki/Site_{n}_(old)) "
        f"| *[Region {n}](https://example.com/r/{n})* | {10 + n} | {NOTES * 2}|"
        for n in range(1, 31)
    ]
    head = "| Class | Site | Region | Height (km) | Notes |\n| --- | --- | --- | --- | --- |"
    source = _page("## Large events\n\n" + head + "\n" + "\n".join(rows))

    text = select(source, "events with height km 30 40 55", 3000).text

    cells = [line for line in text.splitlines() if line.startswith("| ")][2:]
    assert len(cells) == 30 and "All 30 rows shown" in text
    assert all(f"| Site {n} | *Region {n}* | {10 + n} |" in text for n in range(1, 31))
    assert not [line for line in cells if "[" in line or "]" in line or "http" in line]


def test_tables_with_the_same_columns_are_one_list() -> None:
    # One tour is a run of rows under a number: a label row, then rows with an empty first cell.
    def tours(year: int, first: int) -> str:
        head = "| \\# | Stop | Halls played | Dates | Details |\n| --- | --- | --- | --- | --- |"
        rows = []
        for tour in range(first, first + 3):
            rows.append(f"| **{tour}** | Land {tour}a | Town {tour} | May 1 | {NOTES}|")
            rows += [f"|  | Land {tour}{c} | Town {tour} | May 2 | {NOTES}|" for c in "bcdef"]
        return f"### {year}\n\n{head}\n" + "\n".join(rows)

    source = _page(tours(2017, 1), tours(2018, 4), tours(2019, 7))
    assert len(source) > 6000

    text = select(source, "stops played list", 6000).text

    wanted = [f"Land {t}{c}" for t in range(1, 10) for c in "abcdef"]
    assert all(name in text for name in wanted)
    assert "All 54 rows shown" in text and len(text) <= 6000


def test_a_list_that_does_not_fit_or_a_small_key_is_left_as_it_was() -> None:
    long = _page(_events(300, notes="x"))
    assert "All 300 rows shown" not in select(long, "events with height km", 700).text

    key = (
        "## Key\n\n| Class | Meaning |\n| --- | --- |\n| 3 | minor |\n| 4 | major |\n| 5 | severe |"
    )
    text = select(_page(_events(20), key), "events with height km", 3000).text
    assert "All 20 rows shown" in text and "severe" not in text


def test_a_thinned_list_keeps_the_column_that_names_its_rows() -> None:
    rows = [
        f"| {n} | *[Film {n}](/wiki/Film_{n})* | [Director {n}](/wiki/D_{n}) "
        f"| {20_000_000 - n * 1000:,} | {1990 + n} |"
        for n in range(1, 61)
    ]
    head = "| Rank | Title | Director | Admissions | Year |\n| --- | --- | --- | --- | --- |"
    source = _page("## Films\n\n" + head + "\n" + "\n".join(rows))

    text = select(source, "films with admissions between 19 million and 20 million", 2400).text

    assert all(f"| *Film {n}* |" in text for n in range(1, 61))
    assert all(f"{20_000_000 - n * 1000:,}" in text for n in range(1, 61))
    assert "All 60 rows shown; columns left out: Director, Year" in text and len(text) <= 2400


def test_a_grid_of_long_cells_is_left_as_the_page_has_it() -> None:
    cell = "[June 8-9](/wiki/Summit)<br> [Lake Arden](/wiki/Lake_Arden) and a long list of guests"
    rows = [f"| **[Group {n}](/wiki/G{n})** | {cell} | {cell} |" for n in range(1, 21)]
    head = "| Group | 2018 | 2019 |\n| --- | --- | --- |"
    source = _page("## Summit tours\n\n" + head + "\n" + "\n".join(rows) + "\n\n## Notes\n\nTours.")

    text = select(source, "summit tours 2018 2019", 1500).text

    assert "rows shown" not in text


def test_writing_links_as_text_does_not_change_which_grids_are_left_alone() -> None:
    # The link marks count toward a cell's width (41 characters here, 37 as plain text), so a
    # grid of dates and places is still a grid of long cells, not a short list to complete.
    cell = (
        "[Oxbury summit](https://example.com/s/oxbury)<br>May 20-21<br> "
        "[Oxbury](https://example.com/c/oxbury)"
    )
    rows = [
        f"| **[Group {n}](https://example.com/g/{n})** | {cell} | {cell} |" for n in range(1, 21)
    ]
    head = "| Group | 2018 | 2019 |\n| --- | --- | --- |"
    source = _page("## Summit tours\n\n" + head + "\n" + "\n".join(rows) + "\n\n## Notes\n\nEnd.")

    text = select(source, "summit tours 2018 2019", 1500).text

    assert "rows shown" not in text


def test_columns_left_out_are_named_once() -> None:
    rows = [
        f"| {3 + n % 3} | Site {n} | {10 + n} | {NOTES * 2}| {NOTES * 2}|" for n in range(1, 31)
    ]
    head = "| Class | Site | Height (km) | Notes | Notes |\n| --- | --- | --- | --- | --- |"
    source = _page("## Large events\n\n" + head + "\n" + "\n".join(rows))

    text = select(source, "events with height km 30 40 55", 3000).text

    assert "All 30 rows shown; columns left out: Notes (" in text
