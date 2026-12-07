"""Synthetic B3/B6 values exercise the exact-match path used by script grading."""

import pytest
from evals.capability.grade_rules import exact_task_value

from tests.unit.test_capability_tasks import make_task


@pytest.mark.parametrize(
    ("timestamp", "written"),
    [
        ("2024-03-05 00:00:00", "March 5, 2024"),
        ("2024-03-05T00:00:00.000", "2024-03-05"),
        ("2024-03-05T00:00:00.000Z", "05 Mar 2024"),
    ],
)
def test_midnight_cell_matches_written_date_in_both_directions(
    timestamp: str, written: str
) -> None:
    assert exact_task_value(make_task("B3", gold=timestamp), written)
    assert exact_task_value(make_task("B3", gold=written), timestamp)


@pytest.mark.parametrize(
    ("answer", "gold", "correct"),
    [
        ("2024-03-06", "2024-03-05T00:00:00.000", False),
        ("March 5, 2024", "2024-03-05 00:01:00", False),
        ("2024-03-05T00:00:00.0000001", "March 5, 2024", False),
        ("2024-03-05 00:01:00", "2024-03-05 00:01:00", True),
        ("03/05/2024", "2024-03-05T00:00:00Z", False),
        ("42 (row 17)", "42", True),
        ("42 [row 17]", "42", True),
        ("43 (row 17)", "42", False),
        ("42 (row 17) (revised)", "42", False),
        ("42", "42 (row 17)", False),
        ("42 (row 17)", "42 (row 17)", True),
        ("2134", "02134", False),
        ("2134 rows", "02134", False),
        ("02134 (row 17)", "02134", True),
        ("002134", "02134", False),
        ("12.50", "12.5", True),
    ],
)
def test_raw_cell_values(answer: str, gold: str, correct: bool) -> None:
    assert exact_task_value(make_task("B3", gold=gold), answer) is correct


@pytest.mark.parametrize(
    ("answer", "gold", "correct"),
    [
        ("`v2.3.1` (2024-03-05)", "v2.3.1", True),
        ("v2.3.0 (2024-03-05)", "v2.3.1", False),
        ("v2.3.1 (2024-03-05)", "V2.3.1", False),
        ("1.1 (2024-03-05)", "1.10", False),
        ("release(old)", "release", False),
    ],
)
def test_github_release_tag_with_note(answer: str, gold: str, correct: bool) -> None:
    task = make_task("B6", gold=gold, question="Give its tag.")
    assert exact_task_value(task, answer) is correct


def test_pypi_release_count_with_note() -> None:
    task = make_task("B6", gold="12")
    assert exact_task_value(task, "12.0 versions (including prereleases)")
