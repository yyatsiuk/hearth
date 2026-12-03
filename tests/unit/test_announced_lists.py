"""A count or a list introduction earns the items immediately below it."""

import pytest

from hearth.answers.evidence.compose import render
from hearth.answers.passages.select import select
from hearth.models import SearchResponse, SearchResult
from tests.support.fake_engine import page

Q = "What are the current disruptions on the conveyor?"


def report(intro: str, listing: str, *, evidence: bool = True, limit: int = 1100) -> str:
    url = "https://factory.test/status"
    tail = "\n\n".join(f"## Entry {i}\n\nThe conveyor runs during shift {i}." for i in range(65))
    text = f"# Conveyor status\n\n{intro}\n\n{listing}\n\n{tail}"
    if not evidence:
        return select(text, Q, limit).text
    response = SearchResponse(query=Q, results=(SearchResult(title="Conveyor", url=url),))
    return render(response, [page(url, text=text)], Q, limit)


@pytest.mark.parametrize("evidence", [True, False])
@pytest.mark.parametrize(
    "intro",
    [
        "Current disruptions on 3 of 8 stations\n\nUpdated 09:30 local time",
        "Current disruptions on the conveyor:",
        "Check the following current disruptions on the conveyor.",
    ],
)
def test_announced_bullets_follow_their_intro(intro: str, evidence: bool) -> None:
    listing = (
        "- Copper: switch offline\n\n  Staff are working on it."
        "\n- Silver: belt stuck\n- Gold: sensor bent"
    )
    text = report(intro, listing, evidence=evidence)
    assert (
        text.index("Copper: switch offline")
        < text.index("Silver: belt stuck")
        < text.index("Gold: sensor bent")
    )
    assert (
        "skipped" not in text[text.index(intro.splitlines()[0]) : text.index("Gold: sensor bent")]
    )


def test_a_count_stops_at_its_announced_number_and_a_break_ends_the_binding() -> None:
    text = report(
        "Current disruptions on 2 of 3 stations", "- Alpha stopped\n- Bravo slow\n- Cedar nominal"
    )
    assert "- Alpha stopped" in text and "- Bravo slow" in text
    assert "Cedar nominal" not in text
    text = report(
        "Current disruptions on 2 of 3 stations",
        "Previous quarter figures are preliminary.\n\n- Alpha stopped\n- Bravo slow",
    )
    assert "Current disruptions" in text and "Alpha stopped" not in text


@pytest.mark.parametrize("count", [26, 50])
@pytest.mark.parametrize("evidence", [False, True])
def test_an_announced_table_shows_its_first_rows_when_the_end_will_not_fit(
    count: int, evidence: bool
) -> None:
    listing = "| Station | Reason |\n| --- | --- |\n" + "\n".join(
        f"| Switch {i} | threshold {i} |" for i in range(count)
    )
    text = report("Current disruptions on the conveyor:", listing, limit=800, evidence=evidence)
    assert "| Station | Reason |" in text and "| Switch 0 |" in text and "| Switch 1 |" in text
    assert f"| Switch {count - 1} |" not in text
    if evidence:
        assert "words skipped" in text[text.index("| Switch 1 |") :]


def test_a_new_introduction_cannot_stand_in_for_an_item_that_would_not_fit() -> None:
    # The first bullet fits alone, but not with its introduction.
    text = report(
        "The spare conveyor handles current disruptions automatically.\n\n"
        "The conveyor handles current disruptions as follows:",
        "- " + "x" * 350 + "\n- Second item " + "y" * 55,
        evidence=False,
        limit=400,
    )
    assert "automatically." in text and "as follows:" not in text
