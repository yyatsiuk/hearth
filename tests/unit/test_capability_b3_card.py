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


def _latest(
    alone: tuple[int, float, float], added: tuple[int, float, float], p_value: float = 0.0
) -> dict[str, Any]:
    """The later comparison's data: (correct, median seconds, median cost) for each setup."""
    keys = ("correct", "median_seconds", "median_cost_usd")
    return {
        "date": "2027-01-05",
        "hearth": "9.9.9",
        "tasks": 360,
        "alone": dict(zip(keys, alone, strict=True)),
        "with": dict(zip(keys, added, strict=True)),
        "paired": {"only_with": 40, "only_alone": 10, "p": p_value},
    }


def test_the_card_says_right_more_often_faster_and_cheaper_only_when_each_holds() -> None:
    better = _latest((200, 20.0, 0.05), (230, 12.0, 0.03))
    tiles = b3_card.tiles(better)
    assert [(t.title, t.big) for t in tiles] == [
        ("Right more often", "230"),
        ("Faster", "12.0 s"),
        ("Cheaper to run", "$0.030"),
    ]
    assert [(b.label, b.printed) for b in tiles[1].bars] == [
        ("Claude Code alone", "20.0 s"),
        ("Claude Code + hearth", "12.0 s"),
    ]
    # A difference that was not measured, an equal time and an equal cost claim nothing.
    level = b3_card.tiles(_latest((200, 20.0, 0.05), (202, 20.0, 0.05), p_value=0.8))
    assert [t.title for t in level] == ["Right as often", "Same time", "Same cost to run"]
    worse = b3_card.tiles(_latest((200, 12.0, 0.03), (230, 20.0, 0.05)))
    assert [t.title for t in worse][1:] == ["Slower", "Dearer to run"]


def test_only_what_hearth_is_strictly_lowest_on_is_claimed() -> None:
    hearth = [replace(g, context_tokens=5000.0) for g in _full("cc_hearth_public", R1, cost=1.0)]
    rival = [replace(g, context_tokens=8000.0) for g in _full("cc_tavily", set(), cost=0.5)]
    assert b3_card.lowest(_summary(hearth, rival)) == ["the least context (5k tokens)"]
    tied = [replace(g, context_tokens=5000.0) for g in _full("cc_tavily", set(), cost=1.0)]
    assert b3_card.lowest(_summary(hearth, tied)) == []


def test_both_card_layouts_carry_the_date_and_the_tiles() -> None:
    latest = _latest((200, 20.0, 0.05), (230, 12.0, 0.03))
    for layout, width in ((b3_card.WIDE, 880), (b3_card.NARROW, 400)):
        svg = b3_card.card(latest, layout)
        assert svg.startswith(f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}"')
        for words in ("5 January 2027", "hearth 9.9.9", "Right more often", "Faster", "Cheaper"):
            assert words in svg
    assert "5 January 2027" in b3_card.readme_block(latest)
