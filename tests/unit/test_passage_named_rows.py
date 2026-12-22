"""Every row a question names by its key is shown, before any other row is considered."""

import pytest

from hearth.answers.passages.blocks import blocks
from hearth.answers.passages.select import select
from hearth.answers.passages.table_blocks import parse_tables
from hearth.answers.passages.table_named_rows import find_named

_NOTES = "Rewrote the scheduler and retuned the cache for long sessions. " * 4


def _row(version: str, day: int, note: str = "") -> str:
    return f"| [{version}](https://example.com/v/{version}) | March {day}, 2024 | {note} |"


# Newest first, as release tables usually are.
_VERSIONS = (
    "4.11.0", "4.3.0", "4.2.1", "4.2.0", "4.1.11", "4.1.1", "4.1.0", "4.0.0",
    "3.11.0", "3.1.1", "3.1.0", "3.0.0",
)  # fmt: skip
_RICH = {"4.2.0", "4.1.0", "3.11.0", "3.0.0"}  # the other rows have an empty note


def _table(versions: tuple[str, ...], first_day: int) -> str:
    rows = "\n".join(
        _row(v, first_day - i, _NOTES if v in _RICH else "") for i, v in enumerate(versions)
    )
    return f"| Release | Date | Notes |\n| --- | --- | --- |\n{rows}"


def _page() -> str:
    filler = tuple(f"2.{n}.0" for n in range(200, 0, -1))
    return (
        "# Zephyr releases\n\n## Current\n\n"
        + _table(_VERSIONS + filler, 60)
        + "\n\nVersion 9.9.9 is planned for later. "
        + "Releases are announced on the mailing list. " * 30
    )


def _shown(text: str) -> list[str]:
    return [
        line.split("]", 1)[0].removeprefix("| [")
        for line in text.splitlines()
        if line.startswith("| [")
    ]


def _named(page: str, query: str) -> dict[str, int]:
    """The keys the question names, each with how many rows hold it."""
    found = find_named(tuple(parse_tables(blocks(page, 4600))), query)
    return {key: len(rows) for key, rows in found.keys}


@pytest.mark.parametrize(
    "query",
    [
        "4.1.0 4.1.1",
        "Release 4.1.0 4.1.1 4.2.0",
        "release notes for 4.1.0, 4.1.1, 4.1.11, 4.2.0, 4.2.1 and 3.1.1",
        "compare 4.11.0 with 4.1.1",
    ],
)
def test_every_named_version_is_shown_whatever_its_digits_or_its_text(query: str) -> None:
    named = [w.strip(",") for w in query.split() if w[0].isdigit()]
    shown = _shown(select(_page(), query, 4600).text)
    assert set(named) <= set(shown), shown


def test_a_key_is_not_named_by_a_longer_key_or_by_two_keys_side_by_side() -> None:
    assert _shown(select(_page(), "4.1.11", 4600).text) == ["4.1.11"]
    assert _shown(select(_page(), "release 4.1.1", 4600).text) == ["4.1.1"]
    # "4.1.0 and 1.0.0" does not spell 4.0.0 or 3.1.0 once "and" is dropped.
    shown = _shown(select(_page(), "3.11.0 and 4.0.0 and 3.0.0", 4600).text)
    assert set(shown) == {"3.11.0", "4.0.0", "3.0.0"}


def test_a_two_part_version_names_the_rows_of_its_family() -> None:
    shown = _shown(select(_page(), "differences between 4.1 and 3.1", 4600).text)
    assert {"4.1.11", "4.1.1", "4.1.0", "3.1.1", "3.1.0"} <= set(shown), shown
    assert "4.11.0" not in shown and "3.11.0" not in shown
    around = _shown(select(_page(), "what came before 4.1", 4600).text)
    assert around == ["4.2.0", "4.1.11", "4.1.1", "4.1.0", "4.0.0"], around


def test_dates_written_another_way_are_not_reported_missing_when_their_rows_show() -> None:
    rows = "\n".join(f"| March {d}, 2024 | lot {d} |" for d in range(1, 29))
    page = f"| Day | Lot |\n| --- | --- |\n{rows}\n\n" + "Lots ship daily. " * 300
    excerpt = select(page, "2024-03-09 and 2024-03-21", 4600)
    assert "| March 9, 2024 |" in excerpt.text and "| March 21, 2024 |" in excerpt.text
    assert excerpt.absent == ""


def test_a_named_key_with_no_row_is_said_by_name() -> None:
    elsewhere = select(_page(), "4.1.1 9.9.9", 4600)
    assert "4.1.1" in _shown(elsewhere.text) and '"9.9.9"' in elsewhere.note
    nowhere = select(_page(), "4.1.1 7.7.7", 4600)
    assert '"7.7.7"' in nowhere.absent and "7.7.7" not in nowhere.note
    assert select(_page(), "4.1.1 4.2.0", 4600).note == ""


def test_named_rows_that_cannot_all_fit_are_named() -> None:
    excerpt = select(_page(), "4.2.0 4.1.0 3.11.0 3.0.0", 900)
    left = [v for v in ("4.2.0", "4.1.0", "3.11.0", "3.0.0") if v not in _shown(excerpt.text)]
    assert left and _shown(excerpt.text) and len(excerpt.text) <= 900
    assert all(f'"{v}"' in excerpt.note for v in left)


@pytest.mark.parametrize(
    "query",
    [
        "What release came after 4.1.0?",
        "What was released after Release 4.1.0?",
        "the version before 4.1.0",
        "which release preceded 4.1.0",
        "Welche Version kam nach 4.1.0?",
        "Quelle version a suivi 4.1.0 ?",
        "4.1.0 之后是哪个版本",
        "4.1.0の次のバージョン",
    ],
)
def test_a_question_for_a_neighbour_gets_the_rows_on_both_sides(query: str) -> None:
    shown = _shown(select(_page(), query, 4600).text)
    at = shown.index("4.1.0")
    assert shown[at - 1 : at + 2] == ["4.1.1", "4.1.0", "4.0.0"], shown


def test_a_neighbour_at_either_end_of_the_table() -> None:
    top = _shown(select(_page(), "what came after 4.11.0", 4600).text)
    assert top == ["4.11.0", "4.3.0"]
    bottom = _shown(select(_page(), "what came before 2.1.0", 4600).text)
    assert bottom == ["2.2.0", "2.1.0"]


def test_a_table_split_into_blocks_is_one_order_of_rows() -> None:
    page = (
        "# Zephyr releases\n\n## Fourth line\n\n"
        + _table(("4.2.0", "4.1.0", "4.0.0"), 30)
        + "\n\n## Third line\n\n"
        + _table(("3.2.0", "3.1.0", "3.0.0", *(f"2.{n}.0" for n in range(40, 0, -1))), 20)
        + "\n\n"
        + "Releases are announced on the mailing list. " * 30
    )
    assert set(_shown(select(page, "4.0.0 3.2.0 3.0.0", 4600).text)) == {"4.0.0", "3.2.0", "3.0.0"}
    after = _shown(select(page, "which release came after 3.2.0?", 4600).text)
    assert {"4.0.0", "3.2.0", "3.1.0"} <= set(after)


def test_dates_key_their_rows_and_a_key_in_another_column_does_not() -> None:
    days = "\n".join(
        f"| 2024-05-{d:02d} | Q-{100 + d} | {'' if d % 2 else f'replaces Q-{99 + d}'} |"
        for d in range(1, 29)
    )
    page = (
        "# Lot register\n\n| Day | Lot | Remark |\n| --- | --- | --- |\n"
        + days
        + "\n\n"
        + "The register is updated daily. " * 60
    )
    text = select(page, "2024-05-03 2024-05-09 2024-05-21", 4600).text
    assert all(f"| 2024-05-{d} |" in text for d in ("03", "09", "21"))
    # Rows 106 and 112 mention the asked lots in another column; they are not named by it.
    lots = select(page, "Q-105 and Q-111", 4600).text
    assert "| Q-105 |" in lots and "| Q-111 |" in lots
    assert _named(page, "Q-105 and Q-111") == {"Q-105": 1, "Q-111": 1}


def test_names_in_the_key_column_however_much_their_rows_say() -> None:
    plans = [
        ("Aster", "4"),
        ("Aster Pro", "9"),
        ("Bramble Coastal Station Deluxe", "12"),
        ("Cyan", ""),
    ]
    rows = [f"| {name} | {fee} |  |" for name, fee in plans]
    rows += [f"| Plan {n:03d} | {n} | {_NOTES} |" for n in range(20)]
    page = (
        "# Plans\n\n| Plan | Fee | Remark |\n| --- | --- | --- |\n"
        + "\n".join(rows)
        + "\n\n"
        + "Fees are billed monthly. " * 60
    )
    for query in (
        "Aster Pro and Aster",
        "Bramble Coastal Station Deluxe, Cyan and Aster",
        "aster, cyan and aster pro",
    ):
        text = select(page, query, 4600).text
        for name, _ in plans:
            asked = name.lower() in query.lower().replace("aster pro", "~")
            if name == "Aster Pro":
                asked = "aster pro" in query.lower()
            assert (f"| {name} |" in text) == asked, (query, name, text)


def test_an_excluded_key_and_a_compared_amount_name_no_row() -> None:
    rows = "\n".join(f"| R-{n} | {100 * n} km |" for n in range(1, 60))
    page = "# Routes\n\n| Route | Length |\n| --- | --- |\n" + rows
    assert _named(page, "length of R-3, excluding R-7") == {"R-3": 1}
    assert _named(page, "R-2 and routes longer than 500 km") == {"R-2": 1}
    assert _named(page, "the 500 km route and R-2") == {"500 km": 1, "R-2": 1}


def test_an_ordinary_word_names_a_row_only_as_a_name_or_in_a_list() -> None:
    page = "| Part | Role |\n| --- | --- |\n| server | answers |\n| cache | keeps |\n| 7 | spare |"
    assert _named(page, "how does the server cache work") == {}
    assert _named(page, "server and cache") == {"server": 1, "cache": 1}
    assert _named(page, "what does the Cache keep") == {"Cache": 1}
    assert _named(page, "the 7 parts of a server") == {}
