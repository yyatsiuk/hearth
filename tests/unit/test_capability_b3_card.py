"""The README's results card says only what the paired verdicts and the medians support."""

from dataclasses import replace
from typing import Any

from evals.capability import b3_card, b3_summary
from evals.capability.b3_summary import Grade


def _full(arm: str, correct: set[str], *, cost: float = 1.0) -> list[Grade]:
    """Every task of the frozen layout, correct where named, each at the same cost."""
    return [
        Grade(
            f"{row}-{i:02d}",
            row,
            arm,
            1,
            "CORRECT" if f"{row}-{i:02d}" in correct else "NO ANSWER",
            cost,
            cost,
            cost,
            False,
            context_tokens=cost,
        )
        for row, size in b3_summary.ROW_TASKS.items()
        for i in range(1, size + 1)
    ]


def _summary(*sets: list[Grade]) -> dict[str, Any]:
    return b3_summary.summarise([g for grades in sets for g in grades], {}, flags=set())


R1 = {f"R1-{i:02d}" for i in range(1, 31)}


def test_the_card_says_right_more_often_and_cheaper_only_when_both_hold() -> None:
    summary = _summary(
        _full("cc_default", set(), cost=2.0), _full("cc_hearth_installed", R1, cost=1.0)
    )
    accuracy, cost = b3_card.accuracy_tile(summary), b3_card.cost_tile(summary)
    assert accuracy is not None and cost is not None
    assert (accuracy.title, accuracy.big) == ("Right more often", "30")
    assert [(b.label, b.printed) for b in accuracy.bars] == [
        ("Claude Code alone", "0"),
        ("Claude Code + hearth", "30"),
    ]
    assert (cost.title, cost.big, cost.scale) == ("Cheaper to run", "$1.000", 2.0)
    # Two more right is not a measured difference, and an equal median is not cheaper.
    level = _summary(_full("cc_default", set()), _full("cc_hearth_installed", {"R1-01", "R1-02"}))
    accuracy, cost = b3_card.accuracy_tile(level), b3_card.cost_tile(level)
    assert accuracy is not None and accuracy.title == "Right as often"
    assert cost is not None and cost.title == "Same cost to run"


def test_the_reader_tile_holds_its_own_unless_a_similar_tool_was_clearly_ahead() -> None:
    alone = _full("cc_default", set())  # the summary pairs setups only once the baseline exists
    ahead = _summary(
        alone,
        _full("cc_hearth_public", R1),
        _full("cc_tavily", {f"R1-{i:02d}" for i in range(1, 6)}),
        _full("cc_wigolo", set()),
    )
    tile = b3_card.reader_tile(ahead)
    assert tile is not None
    assert (tile.title, tile.big) == ("Holds its own", "30")
    field = tile.bars[1]
    assert (field.label, field.printed, field.start, field.value) == (
        "2 similar tools",
        "0\u20135",
        0,
        5,
    )
    # Wigolo right on the same 30: level is still holding its own.
    level = _summary(
        alone, _full("cc_hearth_public", R1), _full("cc_tavily", set()), _full("cc_wigolo", R1)
    )
    tile = b3_card.reader_tile(level)
    assert tile is not None and tile.title == "Holds its own"
    # Wigolo clearly ahead (30 to 0): the title claims nothing.
    behind = _summary(alone, _full("cc_hearth_public", set()), _full("cc_wigolo", R1))
    tile = b3_card.reader_tile(behind)
    assert tile is not None and tile.title == "As the only web tool"
    assert (tile.bars[1].label, tile.bars[1].printed, tile.bars[1].start) == (
        "1 similar tool",
        "30",
        0.0,
    )


def test_the_footer_names_only_what_hearth_is_strictly_lowest_on() -> None:
    hearth = [replace(g, context_tokens=5000.0) for g in _full("cc_hearth_public", R1, cost=1.0)]
    rival = [replace(g, context_tokens=8000.0) for g in _full("cc_tavily", set(), cost=0.5)]
    assert b3_card.footer(_summary(hearth, rival)) == (
        "Used on its own, hearth also had the least context (5k tokens) of the two web tools"
        " tested."
    )
    tied = [replace(g, context_tokens=5000.0) for g in _full("cc_tavily", set(), cost=1.0)]
    assert b3_card.footer(_summary(hearth, tied)) == ""


def test_both_card_layouts_carry_the_tiles_and_the_footer() -> None:
    summary = _summary(
        _full("cc_default", set(), cost=2.0),
        _full("cc_hearth_installed", R1, cost=1.0),
        _full("cc_hearth_public", R1, cost=1.0),
        _full("cc_tavily", set(), cost=2.0),
    )
    for layout, width in ((b3_card.WIDE, 880), (b3_card.NARROW, 400)):
        svg = b3_card.card(summary, layout)
        assert svg.startswith(f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}"')
        for words in ("Right more often", "Cheaper to run", "Holds its own<"):
            assert words in svg
        assert "lowest typical cost ($1.000)" in svg
