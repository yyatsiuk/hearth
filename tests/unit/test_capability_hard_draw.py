"""Benchmark 2 strata on invented sources; benchmark 1 draws and fingerprints stay identical."""

import hashlib
import json
import random
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path

import pytest
from evals.capability import overlap, sample
from evals.capability.authors import prepare
from evals.capability.fixture import SEED, FixtureModels, FixtureSource
from evals.capability.network import PoolError, Reject
from evals.capability.pools_index import Candidate
from evals.capability.refresh import check, fingerprint, reconcile
from evals.capability.sample import PILOT, draw
from evals.capability.tasks import Record, Task, read_tasks, write_jsonl

# Frozen benchmark-1 tasks; their digests were computed on main before the tier field existed.
BENCHMARK_1 = {
    "3bcc7326579f266e48099dec59c72c89105d0f1b89f77284b7b02906f386cbf9": {
        "id": "A1-01",
        "row": "A1",
        "url": "https://draw.example/a",
        "question": "Q?",
        "gold": "x",
        "locator": "logged-out view",
        "valid_as_of": "2030-01-01",
        "walled": True,
        "cause": "login",
        "manual_gold": True,
        "page_types": ["manual browser view"],
    },
    "92113595557b7b9e792cbb806560db633f71277e2bc85543012d699c5f754b83": {
        "id": "B2-01",
        "row": "B2",
        "url": "https://draw.example/p.pdf",
        "question": "On page 3, Q?",
        "gold": "x",
        "accepted": ["y"],
        "locator": "page 3, char 0",
        "valid_as_of": "2030-01-01",
        "page": 3,
        "page_types": ["pdf"],
    },
    "b08ba12fad8d8b7f6504eb17edf0b1137d6ae4b080f9a2a02565bf4f9e43f976": {
        "id": "B5-01",
        "row": "B5",
        "url": "https://draw.example/c",
        "question": "Q?",
        "gold": "a" * 64,
        "lenient_hashes": ["b" * 64],
        "locator": "pre 1",
        "valid_as_of": "2030-01-01",
        "adapter": True,
    },
}
# The offline fixture's pilot draw on main: journal, public tasks and frozen recipes.
PILOT_JOURNAL = "439328d67b7a12ae44198a1344077a555ff4932201cc4f75780f41a93e859420"
PILOT_TASKS = "81d7d213feabaac54890545516d17490ddc585e83b139c0f8b10fe3095b96992"
PILOT_RECIPES = "3d7e665cd78e75fd11b7b9786710161e8cdcfc14eb284ba94d740e68ea9ca872"


def digest(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def fixture_draw(
    tmp_path: Path, plan: dict[str, tuple[str, ...]]
) -> tuple[FixtureSource, list[Record], list[Record]]:
    blocked = frozenset({overlap.key("https://shared-1.example.test/guide/a2")})
    source = FixtureSource(blocked)
    journal: list[Record] = []
    author = partial(prepare, invoke=FixtureModels(), runtime=tmp_path)
    return source, journal, draw(SEED, plan, source, author, journal.append)


def test_benchmark_1_fingerprints_are_unchanged() -> None:
    for expected, record in BENCHMARK_1.items():
        assert fingerprint(Task.model_validate(record)) == expected, record["id"]


def test_benchmark_1_pilot_draw_is_byte_identical(tmp_path: Path) -> None:
    source, journal, tasks = fixture_draw(tmp_path, PILOT)
    assert digest("".join(json.dumps(e) + "\n" for e in journal).encode()) == PILOT_JOURNAL
    lines = "".join(json.dumps(t, ensure_ascii=False) + "\n" for t in tasks)
    assert digest(lines.encode()) == PILOT_TASKS
    assert digest(json.dumps(sorted(source.recipes.items())).encode()) == PILOT_RECIPES


def test_a_very_hard_tier_is_part_of_the_fingerprint() -> None:
    record = next(iter(BENCHMARK_1.values()))
    plain = Task.model_validate(record)
    tiered = Task.model_validate(record | {"tier": "very hard"})
    assert tiered.tier == "very hard" and fingerprint(tiered) != fingerprint(plain)
    assert tiered.model_dump(mode="json", exclude_none=True)["tier"] == "very hard"
    assert "tier" not in plain.model_dump(mode="json", exclude_none=True)


class Recording:
    """Invented candidates; records each capture's row, ordinal and tier."""

    def __init__(self) -> None:
        self.captures: list[tuple[str, int, str | None]] = []
        self.draws: list[float] = []

    def stream(self, family: str, rng: random.Random) -> Iterator[Candidate]:
        for number in rng.sample(range(10_000), 200):
            yield Candidate(f"https://draw.example/{family}/{number}")

    def check(self, url: str) -> None:
        pass

    def capture(
        self, row: str, n: int, c: Candidate, rng: random.Random, *, tier: str | None = None
    ) -> tuple[str, Record]:
        self.captures.append((row, n, tier))
        self.draws.append(rng.random())
        return c.url, {"blocks": [str(rng.randrange(1000))]} | ({"tier": tier} if tier else {})

    def kept(self, task: Record) -> None:
        pass


def write(row: str, n: int, url: str, evidence: Record, rng: random.Random) -> Record:
    if url.endswith("7"):
        raise Reject("memory screen")
    task = {"id": f"{row}-{n:02}", "row": row, "url": url, "gold": f"{rng.random():.6f}"}
    return task | ({"tier": evidence["tier"]} if "tier" in evidence else {})


def test_hard_and_very_hard_strata_share_a_row() -> None:
    plan = {"B2": ("arxiv", "nist") * 15, "B2 very hard": ("arxiv",) * 3}
    source, log = Recording(), []
    tasks = sample.draw("seed", plan, source, write, log.append)
    assert [t["id"] for t in tasks] == [f"B2-{n:02}" for n in range(1, 34)]
    assert all("tier" not in t for t in tasks[:30])
    assert all(t["tier"] == "very hard" for t in tasks[30:])
    assert {tier for row, n, tier in source.captures if n > 30} == {"very hard"}
    assert {tier for row, n, tier in source.captures if n <= 30} == {None}
    assert all(("tier" in e) == (e["ordinal"] > 30) for e in log)
    # The hard stratum draws exactly what a benchmark-1 row of the same name draws.
    plain: list[Record] = []
    assert sample.draw("seed", {"B2": plan["B2"]}, Recording(), write, plain.append) == tasks[:30]
    assert log[: len(plain)] == plain
    # A journal replays the whole draw, and a resumed draw refuses another stratum's record.
    replay: list[Record] = []
    cut = len(log) - 2
    restored = sample.draw("seed", plan, Recording(), write, replay.append, restored=log[:cut])
    assert restored == tasks and replay == log[cut:]
    tampered = [e | {"tier": "very hard"} if e["ordinal"] == 1 else e for e in log]
    with pytest.raises(ValueError, match="disagrees"):
        sample.draw("seed", plan, Recording(), write, lambda _: None, restored=tampered)


class Fixed(Recording):
    """The same candidates whatever the pool stream, so only the other streams can differ."""

    def stream(self, family: str, rng: random.Random) -> Iterator[Candidate]:
        return iter([Candidate("https://draw.example/fixed/1")])


def test_very_hard_stratum_streams_are_independent_of_the_hard_ones() -> None:
    first = sample.draw("seed", {"B7": ("video-730",)}, Recording(), write, lambda _: None)
    other = sample.draw(
        "seed", {"B7 very hard": ("video-730",)}, Recording(), write, lambda _: None
    )
    assert first[0]["id"] == other[0]["id"] == "B7-01"
    assert first[0]["url"] != other[0]["url"]  # the pool stream
    hard, very = Fixed(), Fixed()
    plain = sample.draw("seed", {"B7": ("video-730",)}, hard, write, lambda _: None)
    tiered = sample.draw("seed", {"B7 very hard": ("video-730",)}, very, write, lambda _: None)
    assert plain[0]["url"] == tiered[0]["url"]
    assert hard.draws != very.draws  # the capture stream
    assert plain[0]["gold"] != tiered[0]["gold"]  # the author stream


def test_strata_and_plans() -> None:
    assert sample.stratum("B4") == ("B4", None)
    assert sample.stratum("B4 very hard") == ("B4", "very hard")
    with pytest.raises(ValueError, match="stratum"):
        sample.stratum("B4 hardest")
    rows = [sample.stratum(key)[0] for key in sample.HARD]
    assert rows == [row for row in ("B1", "B2", "B3", "B4", "B5", "B6", "B7") for _ in (0, 1)]
    assert [sample.stratum(key)[1] for key in sample.HARD] == [None, "very hard"] * 7
    assert all(len(families) == 30 for families in sample.HARD.values())
    assert sample.HARD["B2"] == ("arxiv", "nist", "osti", "scotus", "rfc-pdf") * 6
    assert sample.HARD["B2 very hard"] == ("nist", "osti", "scotus") * 10
    assert sample.HARD["B4"] == sample.HARD["B4 very hard"] == ("wikipedia",) * 30
    assert sample.HARD_PILOT["B2 very hard"] == ("osti",)
    assert set(sample.HARD["B7"]) == {"video-730"} and set(sample.HARD["B7 very hard"]) == {
        "video-long"
    }
    assert sum(map(len, sample.HARD_PILOT.values())) == 14
    assert sample.HARD_PILOT["B3"] == ("csv",) and sample.HARD_PILOT["B3 very hard"] == ("xlsx",)
    # Benchmark 1's plans are untouched.
    assert sum(map(len, sample.FULL.values())) == 190 and sum(map(len, sample.PILOT.values())) == 12


def test_plan_selection_by_design_and_seed() -> None:
    assert sample.plan_for("pilot", "full", block_a_80=False) == sample.PILOT
    assert sample.plan_for("0123456789abcdef", "full", block_a_80=False) == sample.FULL
    assert sample.plan_for("pilot-hard", "hard", block_a_80=False) == sample.HARD_PILOT
    assert sample.plan_for("0123456789abcdef", "hard", block_a_80=False) == sample.HARD
    for seed, design in (("pilot", "hard"), ("pilot-hard", "full")):
        with pytest.raises(ValueError, match="pilot"):
            sample.plan_for(seed, design, block_a_80=False)
    with pytest.raises(ValueError, match="Block A"):
        sample.plan_for("0123456789abcdef", "hard", block_a_80=True)


def test_prior_benchmark_pages_are_never_drawn_again(tmp_path: Path) -> None:
    plan = {"B5": ("docs",) * 3}
    first = sample.draw("seed", plan, Recording(), write, lambda _: None)
    prior = tmp_path / "tasks.jsonl"
    prior.write_text("".join(json.dumps(t) + "\n" for t in first[:2]), encoding="utf-8")
    excluded = sample.prior_pages([prior])
    assert excluded == frozenset(overlap.key(t["url"]) for t in first[:2])
    log: list[Record] = []
    again = sample.draw("seed", plan, Recording(), write, log.append, excluded=excluded)
    assert not {t["url"] for t in again} & {t["url"] for t in first[:2]}
    assert [e["reason"] for e in log if e["decision"] == "rejected"].count(
        "page used by a prior benchmark"
    ) == 2


def test_tier_survives_the_fixture_end_to_end(tmp_path: Path) -> None:
    plan = {
        "B2": ("arxiv",),
        "B2 very hard": ("nist",),
        "B3": ("csv",),
        "B3 very hard": ("xlsx",),
        "B5 very hard": ("docs",),
    }
    source, journal, drawn = fixture_draw(tmp_path, plan)
    assert [t["id"] for t in drawn] == ["B2-01", "B2-02", "B3-01", "B3-02", "B5-01"]
    assert [t.get("tier") for t in drawn] == [None, "very hard", None, "very hard", "very hard"]
    assert [e.get("tier") for e in journal if e["decision"] == "kept"] == [
        t.get("tier") for t in drawn
    ]
    assert source.recipes[drawn[1]["url"]][3]["tier"] == "very hard"
    path = tmp_path / "tasks.jsonl"
    write_jsonl(path, drawn)
    tasks = read_tasks(path)
    assert tasks["B2-02"].tier == "very hard" and tasks["B2-01"].tier is None
    models = FixtureModels()
    start = datetime(2001, 4, 5, 12, tzinfo=UTC)
    before = check(tasks, source.fresh, models, tmp_path, "before", lambda: start)
    later = start + timedelta(hours=1)
    after = check(tasks, source.fresh, models, tmp_path, "after", lambda: later)
    assert {r["status"] for r in before + after} == {"valid"}
    assert all(r["frozen_sha256"] == fingerprint(tasks[r["id"]]) for r in before)
    verified, changes = reconcile(tasks, before, after, start, later)
    assert not changes
    assert [v.get("tier") for v in verified] == [t.get("tier") for t in drawn]


class Exhausted(Recording):
    """Every family but the listed ones yields nothing."""

    def __init__(self, *live: str) -> None:
        super().__init__()
        self.live = live
        self.asked: list[str] = []

    def stream(self, family: str, rng: random.Random) -> Iterator[Candidate]:
        self.asked.append(family)
        return super().stream(family, rng) if family in self.live else iter([])


def test_only_benchmark_1_b4_frames_fall_back_to_each_other() -> None:
    # Benchmark 1's B4 still falls back from an empty frame to the next of rfc, w3c and man7.
    rfc = Exhausted("man7")
    drawn = sample.draw("seed", {"B4": ("rfc",)}, rfc, write, lambda _: None)
    assert rfc.asked == ["rfc", "w3c", "man7"] and "/man7/" in drawn[0]["url"]
    # Wikipedia, benchmark 2's B4 frame for both tiers, has no fallback: an empty frame stops.
    for name in ("B4", "B4 very hard"):
        wiki = Exhausted("rfc", "w3c", "man7")
        with pytest.raises(PoolError, match="B4 wikipedia exhausted"):
            sample.draw("seed", {name: ("wikipedia",)}, wiki, write, lambda _: None)
        assert wiki.asked == ["wikipedia"]
