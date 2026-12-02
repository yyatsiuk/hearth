"""Requested fields in a guide, comparison or schedule carry their concrete values."""

from hearth.passage_blocks import assemble, blocks
from hearth.passage_requested_facts import requested_facts, whole_release
from hearth.passages import select


def _facts(text: str, query: str) -> str:
    page = blocks(text, 8000)
    keep = {i for group in requested_facts(page, query, 8000) for i in group}
    return assemble(tuple(page[i] for i in sorted(keep)))[0]


def test_requested_parameter_with_example_and_definition() -> None:
    page = (
        "# Converting\n\nCalling the default:\n\n```\nconvert(item)\n```\n\n"
        "Adding padding:\n\n```\nconvert(item, width=12)\n```\n\n"
        "- **width** (integer) sets the padded width."
    )
    text = _facts(page, "How do I convert with width?")
    assert "width=12" in text and "sets the padded width" in text
    assert "Calling the default" not in text
    assert not _facts(page, "How do I convert with a prefix?")


def test_table_for_several_named_series_keeps_the_requested_measure() -> None:
    page = (
        "## Distances\n\n| Field | AAA | BBB |\n| --- | --- | --- |\n"
        "| Distance | 20 miles | 40 miles |\n\n"
        "## Revisions\n\n| Revision | AAA | BBB |\n| --- | --- | --- |\n| 4 | 1 | 2 |"
    )
    text = _facts(page, "AAA BBB distance")
    assert "20 miles" in text and "Revisions" not in text
    assert not _facts(page, "AAA BBB speed")


def test_date_and_place_stay_with_the_linked_item_for_each_requested_month() -> None:
    page = (
        "- JAN **4**\n\n  [Stream](https://example.org/one)\n\n  Jan 4, 2030 · Online\n\n"
        "- JAN **5**\n\n  [Meet](https://example.org/two)\n\n  Jan 5, 2030 · Denmark\n\n"
        "- FEB **3**\n\n  [Speak](https://example.org/three)\n\n  Feb 3, 2030 · Denmark"
    )
    text = _facts(page, "January February Denmark talks")
    assert "Meet" in text and "Speak" in text and "Stream" not in text


def test_whole_release_is_only_for_separately_named_sibling_categories() -> None:
    page = blocks(
        "# v4.2.0\n\nOverview.\n\n## Breaking changes\n\nStricter names.\n\n"
        "## Removals\n\nRemoved helpers.\n\n## Repairs\n\nFixed names.",
        5000,
    )
    assert whole_release(page, "4.2 breaking changes removals")
    assert not whole_release(page, "4.2 breaking changes")
    assert not whole_release(page, "7.2 breaking changes removals")


def test_one_requested_time_keeps_only_that_slot_or_the_two_bracketing_it() -> None:
    page = "# Daily service\n\n" + "\n\n".join(
        f"{hour}:{minute:02d} {period} shuttle via the central station"
        for period in ("am", "pm")
        for hour in range(1, 13)
        for minute in range(0, 60, 10)
    )
    exact = select(page, "What is scheduled at 3:30 pm?", 30_000).text
    assert "3:30 pm shuttle" in exact and exact.count("shuttle") == 1
    between = select(page, "Is there a 3:15 pm shuttle?", 30_000).text
    assert "3:10 pm shuttle" in between and "3:20 pm shuttle" in between
    assert between.count("shuttle") == 2
