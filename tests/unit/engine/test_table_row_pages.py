"""Natural-language row selectors, contiguous pages."""

import re
from pathlib import Path

import pytest

from hearth.engine.table.scan import scan


def test_question_words_do_not_turn_place_fragments_into_row_keys(tmp_path: Path) -> None:
    path = tmp_path / "events.csv"
    path.write_text(
        "id,place,kind,status,mag\n"
        "A,Ridge,quake,automatic,9\n"
        "B,Elm,quake,reviewed,4\n"
        "C,Sample Is.,quake,reviewed,2\n"
        "D,File Order Park,quake,reviewed,5\n",
        encoding="utf-8",
    )
    text = scan(path, "What is mag for the first reviewed quake in file order?", 600)
    assert "Rows: 3 matched" in text and "file order" in text
    assert text.index("| B |") < text.index("| C |") < text.index("| D |")
    assert "| A |" not in text
    prefixed = scan(path, "In file order, what is mag for the first reviewed quake?", 600)
    assert "Rows: 3 matched" in prefixed and "No row names:" not in prefixed
    middle = scan(path, "For the first reviewed quake in file order, what is its mag?", 600)
    assert "Rows: 3 matched" in middle and middle.index("| B |") < middle.index("| D |")
    # These same words are meaningful when the caller names the place.
    named = scan(path, "File Order Park mag", 600)
    assert "Rows: 1 matched" in named and "| D |" in named


@pytest.mark.parametrize("count", [11, 58])
def test_every_advertised_page_is_a_consecutive_slice(tmp_path: Path, count: int) -> None:
    path = tmp_path / "counts.csv"
    path.write_text(
        "id,kind,score\n" + "".join(f"A{i:02},amber,{100000 + i}\n" for i in range(count)),
        encoding="utf-8",
    )
    start = 0
    while start < count:
        reply = scan(path, "amber score", 310, start=start)
        page, _, last = reply.partition("Last matching row in file order:")
        ids = re.findall(r"^\| A(\d+) \|", page, re.M)
        assert ids and [int(i) for i in ids] == list(range(start, start + len(ids)))
        if last:
            assert start == 0 and f"| A{count - 1:02} |" in last
        if start:
            assert f"rows {start + 1}-{start + len(ids)} shown" in page
        start += len(ids)
        if start < count:
            assert f"Next rows: offset={start} " in page
    beyond = scan(path, "amber score", 310, start=count)
    assert "past" in beyond and "Next rows" not in beyond


def test_interior_question_word_and_ordered_alternatives(tmp_path: Path) -> None:
    path = tmp_path / "names.csv"
    path.write_text(
        "site,group,score\nPlain,Blue,1\nDelta Is.,Blue,2\nElm,Red,3\nVale,Blue,4\nFir,Red,5\n",
        encoding="utf-8",
    )
    text = scan(path, "Which Blue score is recorded in file order?", 600)
    assert "Rows: 3 matched" in text
    # Without an order request, keys in different parts alternate. An explicit
    # order request must still start at the first physical match across the keys.
    ordered = scan(path, "Red or Blue score in file order", 600)
    assert re.findall(r"^\| (Plain|Delta Is\.|Elm|Vale|Fir) \|", ordered, re.M) == [
        "Plain",
        "Delta Is.",
        "Elm",
        "Vale",
        "Fir",
    ]


def test_removing_a_question_phrase_does_not_create_a_column_binding(tmp_path: Path) -> None:
    path = tmp_path / "tasks.csv"
    path.write_text(
        "id,status,comment\nA,reviewed,done\nB,reviewed,reviewed again\nC,pending,open\n",
        encoding="utf-8",
    )
    text = scan(path, "What is comment for the first reviewed in file order?", 600)
    assert "Rows: 2 matched" in text and text.index("| A |") < text.index("| B |")


def test_optional_last_record_does_not_displace_a_page_of_short_rows(tmp_path: Path) -> None:
    path = tmp_path / "counts.csv"
    rows = [f"A{i},blue,{i}" for i in range(39)] + ["A39,blue," + "x" * 2000]
    path.write_text("id,group,score\n" + "\n".join(rows), encoding="utf-8")
    reply = scan(path, "blue score", 600)
    assert "offset=12 " in reply and "Last matching row" not in reply
    partial = scan(path, "score", 600, start=12)
    assert "rows 13-24 shown" in partial and "| A12 |" in partial
