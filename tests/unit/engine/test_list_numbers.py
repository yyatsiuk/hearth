"""An ordered list shows the numbers the page shows: HTML's ordinal rules, kept literal.

Markdown renderers number a list from its first item, whatever the other items say, so a
countdown or a list with a `value` would be renumbered. Those items keep their number as text.
"""

from datetime import UTC, datetime

import pytest

from hearth.engine.direct.client import RawResource
from hearth.engine.extract.distiller import distill
from hearth.engine.extract.markdown import to_markdown
from hearth.engine.http_first.extract import layout_free_snapshot
from tests.unit.engine.test_extraction import md, n


def _ol(*labels: str, values: dict[str, str] | None = None, **attrs: str) -> str:
    items = tuple(
        n("li", label, **({"value": values[label]} if values and label in values else {}))
        for label in labels
    )
    return md(n("ol", "", *items, **attrs))


def test_a_reversed_list_counts_down_from_its_start() -> None:
    assert _ol("Cedar", "Oak", "Pine", reversed="", start="3") == (
        "- 3\\. Cedar\n- 2\\. Oak\n- 1\\. Pine"
    )


def test_a_reversed_list_without_a_start_begins_at_its_item_count() -> None:
    assert _ol("Cedar", "Oak", "Pine", reversed="") == "- 3\\. Cedar\n- 2\\. Oak\n- 1\\. Pine"
    assert _ol("Cedar", "Oak", reversed="", start="10") == "- 10\\. Cedar\n- 9\\. Oak"


def test_a_value_resets_the_running_number() -> None:
    assert _ol("Red", "Grey", "Brown", values={"Grey": "7"}, start="4") == (
        "- 4\\. Red\n- 7\\. Grey\n- 8\\. Brown"
    )
    assert _ol("A", "B", "C", "D", "E", values={"B": "10"}, reversed="") == (
        "- 5\\. A\n- 10\\. B\n- 9\\. C\n- 8\\. D\n- 7\\. E"
    )


def test_a_list_that_numbers_as_markdown_would_stays_a_markdown_list() -> None:
    assert _ol("Red", "Grey", start="4") == "4. Red\n5. Grey"
    assert _ol("Red", "Grey", values={"Red": "7"}) == "7. Red\n8. Grey"
    assert _ol("Red", "Grey", values={"Grey": "2"}) == "1. Red\n2. Grey"
    assert _ol("Red", "Grey", start="0") == "0. Red\n1. Grey"


def test_numbers_that_cannot_be_read_are_ignored_as_a_browser_ignores_them() -> None:
    assert _ol("Red", "Grey", start="soon") == "1. Red\n2. Grey"
    assert _ol("Red", "Grey", start=" +3 ") == "3. Red\n4. Grey"
    assert _ol("Red", "Grey", start="3rd") == "3. Red\n4. Grey"
    assert _ol("Red", "Grey", start="99999999999") == "1. Red\n2. Grey"
    assert _ol("Red", "Grey", values={"Grey": "x"}, start="5") == "5. Red\n6. Grey"
    assert _ol("Red", "Grey", reversed="", start="") == "- 2\\. Red\n- 1\\. Grey"


def test_a_count_below_one_keeps_its_sign() -> None:
    assert _ol("Red", "Grey", "Brown", reversed="", start="1") == (
        "- 1\\. Red\n- 0\\. Grey\n- -1\\. Brown"
    )


def test_value_on_an_unordered_list_item_means_nothing() -> None:
    assert md(n("ul", "", n("li", "Red", value="7"), n("li", "Grey"))) == "- Red\n- Grey"


def test_a_literal_item_keeps_its_nested_content_under_its_label() -> None:
    output = md(
        n(
            "ol",
            "",
            n("li", "Red", n("ul", "", n("li", "Fox"))),
            n("li", "Grey", n("ul", "", n("li", "Wolf"))),
            reversed="",
        )
    )
    assert output == "- 2\\. Red\n  - Fox\n- 1\\. Grey\n  - Wolf"


@pytest.mark.parametrize(
    ("kind", "labels"),
    [
        ("a", ["a", "b", "c"]),
        ("A", ["A", "B", "C"]),
        ("i", ["i", "ii", "iii"]),
        ("I", ["I", "II", "III"]),
    ],
)
def test_a_lettered_or_roman_list_keeps_the_marker_the_page_shows(
    kind: str, labels: list[str]
) -> None:
    expected = "\n".join(f"- {label}\\. Item {index}" for index, label in enumerate(labels, 1))
    assert _ol("Item 1", "Item 2", "Item 3", type=kind) == expected


def test_letters_and_numerals_run_past_the_first_alphabet_and_the_ones_that_exist() -> None:
    letters = md(
        n("ol", "", n("li", "Last", value="26"), n("li", "Next"), n("li", "More"), type="a")
    )
    assert letters == "- z\\. Last\n- aa\\. Next\n- ab\\. More"
    numerals = md(n("ol", "", n("li", "Four", value="4"), n("li", "Nine", value="9"), type="I"))
    assert numerals == "- IV\\. Four\n- IX\\. Nine"
    # Neither system has a symbol for zero or a negative number: the page falls back to digits.
    assert _ol("A", "B", start="0", type="a") == "- 0\\. A\n- a\\. B"
    assert _ol("A", type="i", start="4000") == "- 4000\\. A"


def test_the_page_from_the_report_numbers_its_teams_as_the_page_does() -> None:
    markup = b"""<!doctype html><html><body><main><article><h1>Results</h1>
    <ol reversed start="3"><li>Cedar Falcons</li><li>Oak Tigers</li><li>Pine Owls</li></ol>
    <h2>Other places</h2>
    <ol start="4"><li>Red Foxes</li><li value="7">Grey Wolves</li><li>Brown Bears</li></ol>
    <h2>Plain</h2><ol><li>One</li><li>Two</li></ol>
    </article></main></body></html>"""
    snapshot = layout_free_snapshot(
        RawResource("about:blank", "about:blank", 200, {}, markup, datetime.now(UTC))
    )
    markdown = to_markdown(distill(snapshot).tree)
    assert "- 3\\. Cedar Falcons\n- 2\\. Oak Tigers\n- 1\\. Pine Owls" in markdown
    assert "- 4\\. Red Foxes\n- 7\\. Grey Wolves\n- 8\\. Brown Bears" in markdown
    assert "1. One\n2. Two" in markdown
