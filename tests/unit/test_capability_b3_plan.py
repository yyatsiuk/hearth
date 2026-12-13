"""Benchmark 3's plan, row names and the very hard dials those rows keep."""

import random
from collections import Counter
from collections.abc import Iterator

import pytest
from evals.capability import sample
from evals.capability.b3_plan import arms_for, number_tasks
from evals.capability.design_b3 import (
    B3,
    B3_FIRST,
    B3_PILOT,
    B3_PILOT_SEED,
    LABELS,
    behaves_as,
    tier_for,
)
from evals.capability.pools_index import Candidate
from evals.capability.sample import journaled_retailers
from evals.capability.tasks import Record, Task


def test_b3_rows_sizes_and_labels() -> None:
    assert list(B3) == [
        "R1",
        "R2",
        "R3",
        "R4",
        "R5",
        "R6",
        "R7",
        "R8",
        "T1",
        "W1",
        "W2",
        "W3",
    ]
    assert {row: len(families) for row, families in B3.items()} == {
        "R1": 30,
        "R2": 30,
        "R3": 20,
        "R4": 30,
        "R5": 30,
        "R6": 20,
        "R7": 30,
        "R8": 30,
        "T1": 30,
        "W1": 60,
        "W2": 30,
        "W3": 20,
    }
    assert sum(map(len, B3.values())) == 360
    assert LABELS["R1"] == "JavaScript pages"
    assert LABELS["R3"] == "Scanned PDFs"
    assert LABELS["T1"] == "Find, then read"
    assert LABELS["W1"] == "Shop product pages"
    assert LABELS["W3"] == "Unreadable pages"
    assert set(LABELS) == set(B3)


def test_hearth_added_runs_once_on_every_first_pass_task_and_never_repeats() -> None:
    tasks = number_tasks(
        [
            (f"{row}-{i:02d}", row, "q")
            for row, frames in B3.items()
            for i in range(1, len(frames) + 1)
        ]
    )
    for task in tasks:
        first = arms_for(task, 1)
        assert first.count("cc_hearth_added") == first.count("cc_hearth3") == 1
        assert first.count("cc_default") == 1
        assert arms_for(task, 2) == (["cc_default", "cc_hearth3"] if task.index <= 10 else [])


def test_reused_rows_keep_benchmark_2_very_hard_families() -> None:
    # Except R1, whose B1 frame drops PyPI project pages after the trial (PROTOCOL-3, R1).
    assert B3["R1"] == ("js-web",) * 30
    # Except NIST, narrowed at the pilot to its Special Publication series (PROTOCOL-3, R2).
    assert B3["R2"] == ("nist-sp", "osti", "scotus") * 10
    assert B3["R4"] == ("csv", "xlsx") * 15
    assert B3["R5"] == ("wikipedia",) * 30
    assert B3["R6"] == ("docs",) * 20
    assert B3["R7"] == ("pypi", "github") * 15
    assert B3["R8"] == ("video-long",) * 30
    assert behaves_as("R1") == "B1" and behaves_as("R6") == "B5" and behaves_as("B2") == "B2"
    assert tier_for("R2", None) == "very hard" and tier_for("B2", None) is None
    # T1 takes the R2, R4, R5 and R8 frames, eight then eight then seven then seven.
    assert Counter(B3["T1"]) == {
        "nist-sp": 3,
        "osti": 3,
        "scotus": 2,
        "csv": 4,
        "xlsx": 4,
        "wikipedia": 7,
        "video-long": 7,
    }
    assert Counter(B3["W2"]) == {"shared": 15, "tranco": 15}
    assert B3["W3"] == ("missing",) * 10 + ("walled",) * 10
    assert B3["W1"] == ("shop",) * 60 and B3["R3"] == ("scanned",) * 20


def test_b3_plan_selection() -> None:
    assert B3_PILOT_SEED == "pilot-3"
    assert sample.plan_for("pilot-3", "b3", block_a_80=False) == B3_PILOT
    assert sample.plan_for("0123456789abcdef", "b3", block_a_80=False) == B3
    assert sum(map(len, B3_PILOT.values())) == 12
    assert [sample.stratum(key) for key in B3_PILOT] == [(row, None) for row in B3]
    for seed, design in (("pilot", "b3"), ("pilot-3", "full"), ("pilot-hard", "b3")):
        try:
            sample.plan_for(seed, design, block_a_80=False)
        except ValueError as error:
            assert "pilot" in str(error)
        else:
            raise AssertionError(f"{seed} {design} was accepted")
    try:
        sample.plan_for("0123456789abcdef", "b3", block_a_80=True)
    except ValueError as error:
        assert "Block A" in str(error)
    else:
        raise AssertionError("Block A cut was accepted")


class Recording:
    def __init__(self) -> None:
        self.tiers: list[str | None] = []

    def stream(self, family: str, rng: random.Random) -> Iterator[Candidate]:
        yield Candidate(f"https://draw.example/{family}")

    def check(self, url: str) -> None:
        pass

    def capture(
        self, row: str, n: int, c: Candidate, rng: random.Random, *, tier: str | None = None
    ) -> tuple[str, Record]:
        self.tiers.append(tier)
        return c.url, {"tier": tier} if tier else {}

    def kept(self, task: Record) -> None:
        pass


def write(row: str, n: int, url: str, evidence: Record, rng: random.Random) -> Record:
    task: Record = {"id": f"{row}-{n:02d}", "row": row, "url": url, "gold": "x"}
    if "tier" in evidence:
        task["tier"] = evidence["tier"]
    return task


def test_reused_rows_are_captured_at_the_very_hard_tier() -> None:
    source = Recording()
    plan = {"R1": ("js",), "R6": ("docs",), "W1": ("shop",)}
    tasks = sample.draw("seed", plan, source, write, lambda _: None)
    assert [t["row"] for t in tasks] == ["R1", "R6", "W1"]
    assert source.tiers == ["very hard", "very hard", None]
    assert tasks[0]["tier"] == "very hard" and "tier" not in tasks[2]


def test_an_r6_task_is_a_code_task() -> None:
    task = Task.model_validate(
        {
            "id": "R6-01",
            "row": "R6",
            "url": "https://draw.example/code",
            "question": "Read https://draw.example/code. Quote the block.",
            "gold": "a" * 64,
            "lenient_hashes": ["b" * 64],
            "locator": "pre 1",
            "valid_as_of": "2030-01-01",
            "tier": "very hard",
        }
    )
    assert task.row == "R6" and behaves_as(task.row) == "B5"
    try:
        Task.model_validate(
            {
                "id": "R6-02",
                "row": "R6",
                "url": "https://draw.example/code",
                "question": "Q",
                "gold": "not-a-hash",
                "locator": "pre 1",
                "valid_as_of": "2030-01-01",
            }
        )
    except ValueError:
        pass
    else:
        raise AssertionError("R6 accepted prose gold")


def test_the_first_scored_plan_is_24_questions_with_a_fresh_seed() -> None:
    assert sum(map(len, B3_FIRST.values())) == 24
    assert sample.plan_for("0123456789abcdef", "b3-first", block_a_80=False) == B3_FIRST
    assert all(frame in set(B3[row]) for row, frames in B3_FIRST.items() for frame in frames)
    assert Counter(B3_FIRST["W2"]) == {"shared": 3, "tranco": 3}
    with pytest.raises(ValueError):
        sample.plan_for("pilot-3", "b3-first", block_a_80=False)


def test_a_resumed_first_draw_keeps_the_cap_for_journaled_retailers() -> None:
    prior = [
        {"row": "W1", "source_url": "https://www.shop-a.example/p/1"},
        {"row": "W1", "source_url": "https://shop-b.example/p/2"},
        {"row": "R1", "source_url": "https://docs.example/x"},
    ]
    assert journaled_retailers(prior, 47) == {"shop-a.example": 47, "shop-b.example": 47}


def test_rows_cut_the_b3_plan_and_nothing_else() -> None:
    cut = sample.rows_of(B3, "R2, T1", "b3")
    assert list(cut) == ["R2", "T1"] and cut["R2"] == B3["R2"]
    with pytest.raises(ValueError, match="unknown rows"):
        sample.rows_of(B3, "R9", "b3")
    with pytest.raises(ValueError, match="benchmark 3 plan only"):
        sample.rows_of(B3_FIRST, "R1", "b3-first")
