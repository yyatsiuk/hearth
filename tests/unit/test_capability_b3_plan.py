"""Benchmark 3's plan, row names and the very hard dials those rows keep."""

import random
from collections import Counter
from collections.abc import Iterator
from itertools import islice

import pytest
from evals.capability import b3_manifest, sample
from evals.capability.b3_plan import BenchTask, arms_for, number_tasks
from evals.capability.design_b3 import (
    B3,
    B3_FIRST,
    B3_PILOT,
    B3_PILOT_SEED,
    LABELS,
    behaves_as,
    tier_for,
)
from evals.capability.network import PoolError, Reject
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


def test_pass_3_runs_playwright_in_its_own_browser_on_the_w_rows_only() -> None:
    # PROTOCOL-3, "Playwright in its own browser on W (2026-12-14)": pass 1 attached Playwright
    # to the shared Chrome profile on W; pass 3 runs its default launch there, nothing else.
    tasks = number_tasks(
        [
            (f"{row}-{i:02d}", row, "q")
            for row, frames in B3.items()
            for i in range(1, len(frames) + 1)
        ]
    )
    for task in tasks:
        on_w = task.row.startswith("W")
        assert arms_for(task, 3) == (["cc_playwright"] if on_w else [])
        assert ("cc_playwright_ext" in arms_for(task, 1)) == on_w
    assert sum(len(arms_for(task, 3)) for task in tasks) == 110
    # The main plan's manifests keep expecting passes 1 and 2 only.
    assert b3_manifest.PASSES == (1, 2)
    assert b3_manifest.expected(3, tasks) == {
        (task.id, "cc_playwright", 3) for task in tasks if task.row.startswith("W")
    }


def test_reader_arms_and_installed_hearth_run_on_every_task_others_keep_scope() -> None:
    # PROTOCOL-3, "Reader arms on all 360 (2026-12-14)". Before it, cc_hearth_public ran on
    # W1 and W2 (90) and wigolo, Playwright and Crawl4AI on the first 190.
    tasks = number_tasks(
        [
            (f"{row}-{i:02d}", row, "q")
            for row, frames in B3.items()
            for i in range(1, len(frames) + 1)
        ]
    )
    assert len(B3) == 12 and len(tasks) == 360
    for task in tasks:
        arms = arms_for(task, 1)
        browser = "cc_playwright_ext" if task.row.startswith("W") else "cc_playwright"
        readers = ("cc_hearth_public", "cc_wigolo", browser, "cc_crawl4ai")
        for arm in (*readers, "cc_tavily", "cc_pagesift"):
            assert arms.count(arm) == 1, (task.id, arm)
        assert len(arms) == len(set(arms))
        # After every older arm, so cutting it never reorders or drops another arm; the two
        # rival readers follow it in every task.
        assert arms[-3:] == ["cc_hearth_installed", "cc_tavily", "cc_pagesift"]
        assert arms.count("cc_hearth_installed") == 1
    first = Counter(arm for task in tasks for arm in arms_for(task, 1))
    # The Playwright arm keeps its launch per row: its own browser on R and T (250 tasks),
    # the --extension attach on W (60 + 30 + 20). Together they cover all 360.
    assert first == {
        "cc_default": 360,
        "cc_hearth3": 360,
        "cc_hearth_added": 360,
        "cc_hearth_public": 360,
        "cc_hearth_installed": 360,
        "cc_wigolo": 360,
        "cc_playwright": 250,
        "cc_playwright_ext": 110,
        "cc_crawl4ai": 360,
        "cc_tavily": 360,
        "cc_pagesift": 360,
        "gk_default": 120,
        "gk_hearth": 120,
        "cx_default": 48,
        "cx_hearth3": 48,
    }
    second = Counter(arm for task in tasks for arm in arms_for(task, 2))
    assert second == {"cc_default": 120, "cc_hearth3": 120}


def test_an_unknown_row_has_no_schedule() -> None:
    with pytest.raises(ValueError, match="unknown row"):
        arms_for(BenchTask("X1-01", "X1", "q", 1, 1), 1)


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


class Tables(Recording):
    def stream(self, family: str, rng: random.Random) -> Iterator[Candidate]:
        for number in range(1, 501):
            yield Candidate(f"https://draw.example/{number}.{family}", family)

    def capture(
        self, row: str, n: int, c: Candidate, rng: random.Random, *, tier: str | None = None
    ) -> tuple[str, Record]:
        if n == 13 and c.kind == "csv":
            raise Reject("too few data rows")
        if c.url == "https://draw.example/7.xlsx":
            raise Reject("no qualifying later sheet")
        return super().capture(row, n, c, rng, tier=tier)


def test_full_r4_resumes_a_csv_shortfall_in_the_same_xlsx_stream() -> None:
    plan = {"R4": B3["R4"]}
    journal: list[Record] = []
    tasks = sample.draw("seed", plan, Tables(), write, journal.append)
    assert len(tasks) == 30
    # Six keeps per format, then CSVs 7 through 206 fail. The next workbook fails too.
    assert [(e["attempt"], e["pool"], e.get("shortfall_from")) for e in journal[211:215]] == [
        (200, "csv", None),
        (201, "xlsx", "csv"),
        (202, "xlsx", "csv"),
        (1, "xlsx", None),
    ]
    assert [t["url"] for t in tasks[12:15]] == [
        "https://draw.example/8.xlsx",
        "https://draw.example/9.xlsx",
        "https://draw.example/207.csv",
    ]
    # Resume at the old stop, during the replacement and after its keep.
    for cut in (212, 213, 214):
        prior = journal[:cut]
        more: list[Record] = []
        resumed = sample.draw("seed", plan, Tables(), write, more.append, restored=prior)
        assert resumed == tasks and more == journal[cut:]
        assert all(resumed[i] is prior[i]["task"] for i in range(12))


def test_full_r4_stops_if_the_replacement_workbooks_also_fail() -> None:
    class Unusable(Tables):
        def check(self, url: str) -> None:
            raise Reject("ineligible address")

    events: list[Record] = []
    with pytest.raises(PoolError, match="R4 attempt limit exceeded"):
        sample.draw("seed", {"R4": B3["R4"]}, Unusable(), write, events.append)
    assert Counter(e["pool"] for e in events) == {"csv": 200, "xlsx": 200}


@pytest.mark.parametrize("empty,other,slot", [("xlsx", "csv", 4), ("csv", "xlsx", 3)])
def test_full_r4_continues_the_other_order_when_one_runs_out(
    empty: str, other: str, slot: int
) -> None:
    class Short(Recording):
        def stream(self, family: str, rng: random.Random) -> Iterator[Candidate]:
            yield from islice(Tables().stream(family, rng), 2 if family == empty else 40)

        def check(self, url: str) -> None:
            if url.endswith(f"/2.{empty}") or url.endswith(f"/{slot - 1}.{other}"):
                raise Reject("unsuitable table")

    plan = {"R4": B3["R4"]}
    journal: list[Record] = []
    tasks = sample.draw("seed", plan, Short(), write, journal.append)
    assert len(tasks) == 30
    assert [t["url"] for t in tasks if t["url"].endswith(other)] == [
        f"https://draw.example/{i}.{other}" for i in range(1, 31) if i != slot - 1
    ]
    assert [
        (e["attempt"], e["pool"], e.get("shortfall_from")) for e in journal[slot - 1 : slot + 3]
    ] == [
        (1, empty, None),
        (2, other, empty),
        (3, other, empty),
        (1, other, None),
    ]
    assert journal[slot + 3]["shortfall_from"] == empty
    resumed: list[Record] = []
    assert (
        sample.draw("seed", plan, Short(), write, resumed.append, restored=journal[:slot]) == tasks
    )
    assert resumed == journal[slot:]


def test_full_r4_catalogue_failure_pauses_without_rejecting_or_switching() -> None:
    class Timeout(Tables):
        def stream(self, family: str, rng: random.Random) -> Iterator[Candidate]:
            if family == "xlsx":
                yield from islice(super().stream(family, rng), 10)
                raise Reject("transfer failed while online (curl exit 28)")
            yield from super().stream(family, rng)

    plan = {"R4": B3["R4"]}
    prior: list[Record] = []
    tasks = sample.draw("seed", plan, Tables(), write, prior.append)
    cut = next(i for i, e in enumerate(prior) if e["ordinal"] == 18)
    # The old sampler logged a rejection on the first attempt at slot 18.
    old = [
        *prior[:cut],
        {
            "row": "R4",
            "ordinal": 18,
            "attempt": 1,
            "pool": "xlsx",
            "decision": "rejected",
            "reason": "transfer failed while online (curl exit 28)",
        },
    ]
    more: list[Record] = []
    for prefix in (prior[:cut], old):
        with pytest.raises(PoolError, match="catalogue"):
            sample.draw("seed", plan, Timeout(), write, more.append, restored=prefix)
        assert not more
    resumed = sample.draw("seed", plan, Tables(), write, more.append, restored=old)
    assert resumed[:17] == tasks[:17] and len(resumed) == 30
    assert (more[0]["ordinal"], more[0]["attempt"], more[0]["pool"]) == (18, 2, "xlsx")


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


def test_a_task_keeps_its_slot_number_when_slices_finish_out_of_order() -> None:
    tasks = number_tasks([("T1-17", "T1", "q"), ("T1-01", "T1", "q"), ("T1-24", "T1", "q")])
    assert [t.index for t in tasks] == [17, 1, 24]
    assert "cx_default" in arms_for(tasks[1], 1) and "cx_default" not in arms_for(tasks[0], 1)


def test_ids_without_an_ordinal_are_numbered_by_position() -> None:
    tasks = number_tasks([("a", "R1", "q"), ("b", "R1", "q"), ("R2-x", "R2", "q")])
    assert [t.index for t in tasks] == [1, 2, 1]
