"""T1 drawn in slices, one part per frame, with R2's, R4's and R8's supply rules (PROTOCOL-3)."""

import json
import random
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from evals.capability import pools, sample, slots_b3
from evals.capability.design_b3 import B3, OSTI_LONG, R8_RESERVE, SCOTUS_RESERVE
from evals.capability.find_b3 import DocumentName
from evals.capability.network import PoolError, Reject
from evals.capability.pools_index import Candidate
from evals.capability.tasks import Record

from tests.unit.test_capability_b3_r8 import source, write

SEED = "0123456789abcdef"
PLAN = {"T1": B3["T1"]}
KIND = {"nist-sp": "pdf", "osti": "pdf", "scotus": "pdf", "wikipedia": "page"}
KIND |= {"video-long": "video", R8_RESERVE: "video", "csv": "csv", "xlsx": "xlsx"}
KIND |= {OSTI_LONG: "pdf", SCOTUS_RESERVE: "pdf"}


class Frames:
    """Each family yields `size` named documents; `bad` URLs fail qualification.

    `lists` replaces a family's documents. Yielded names form the uniqueness frame, as in
    LiveSource.
    """

    def __init__(
        self,
        sizes: dict[str, int] | None = None,
        bad: frozenset[str] = frozenset(),
        lists: dict[str, list[Candidate]] | None = None,
    ):
        self.sizes = sizes or {}
        self.bad = bad
        self.lists = lists or {}
        self.opened: list[str] = []
        self.names: list[tuple[str, DocumentName]] = []

    def stream(self, family: str, rng: random.Random) -> Iterator[Candidate]:
        self.opened.append(family)
        for c in self.lists.get(family) or [self.make(family, i) for i in range(self.size(family))]:
            if c.title:
                self.names.append((c.url, DocumentName(c.title, c.publisher, c.year)))
            yield c

    def size(self, family: str) -> int:
        return self.sizes.get(family, 40)

    @staticmethod
    def make(family: str, i: int, title: str = "") -> Candidate:
        url = f"https://draw.example/{family}/{i}"
        name = title or f"{family} {i}"
        return Candidate(url, KIND[family], title=name, publisher="P", year="2020")

    def frame_names(self, url: str) -> list[DocumentName]:
        return [name for seen, name in self.names if seen != url]

    def check(self, url: str) -> None:
        return None

    def capture(self, row: str, n: int, c: Candidate, rng: random.Random, **_: Any) -> Any:
        if c.url in self.bad:
            raise Reject("too few PDF pages")
        return c.url, {}

    def kept(self, task: Record) -> None:
        return None


def by_slot(events: list[Record]) -> list[tuple[int, int, str, str]]:
    return [(e["ordinal"], e["attempt"], e["pool"], e["decision"]) for e in events]


@pytest.mark.parametrize("text", ["1-8", "9-16", "17-23", "24-30", "1-16", "1-30"])
def test_natural_t1_slices_are_accepted(text: str) -> None:
    slots_b3.check("T1", B3["T1"], slots_b3.parse(text))


@pytest.mark.parametrize(
    "text,error",
    [
        ("1-7", "osti"),
        ("2-8", "nist-sp"),
        ("9-15", "csv/xlsx"),
        ("10-16", "csv/xlsx"),
        ("17-24", "video-long"),
        ("24-31", "goes past"),
        ("0-8", "at least 1"),
        ("8-1", "at least 1"),
        ("9", "FIRST-LAST"),
    ],
)
def test_a_slice_that_splits_a_family_is_refused(text: str, error: str) -> None:
    with pytest.raises(ValueError, match=error):
        slots_b3.check("T1", B3["T1"], slots_b3.parse(text))


def test_a_slice_opens_only_its_own_streams() -> None:
    frames = Frames()
    log: list[Record] = []
    tasks = sample.draw(SEED, PLAN, frames, write, log.append, slots=(9, 16))
    assert [t["id"] for t in tasks] == [f"T1-{n:02d}" for n in range(9, 17)]
    assert frames.opened == ["csv", "xlsx"]
    assert {e["ordinal"] for e in log} == set(range(9, 17))


def test_a_part_begun_without_slots_replays_unchanged_as_the_first_slice() -> None:
    bad = frozenset(
        f"https://draw.example/{f}/{i}" for f in (OSTI_LONG, "scotus") for i in range(5)
    )
    whole: list[Record] = []
    sample.draw(SEED, PLAN, Frames(bad=bad), write, whole.append)
    first = [e for e in whole if e["ordinal"] <= 8]
    # The running part stopped inside slot 3 (as p9 did, 2026-12-13).
    cut = next(i for i, e in enumerate(whole) if e["ordinal"] == 3) + 2
    more: list[Record] = []
    frames = Frames(bad=bad)
    tasks = sample.draw(SEED, PLAN, frames, write, more.append, restored=whole[:cut], slots=(1, 8))
    assert whole[:cut] + more == first
    assert len(tasks) == 8 and set(frames.opened) == {"nist-sp", OSTI_LONG, "scotus"}
    replayed: list[Record] = []
    kept = sample.draw(
        SEED, PLAN, frames, write, replayed.append, restored=first, kept_only=True, slots=(1, 8)
    )
    assert kept == tasks and not replayed


def test_t1_video_slots_continue_from_the_reserve_without_an_empty_attempt() -> None:
    bad = frozenset({"https://draw.example/video-long/2"})
    frames = Frames({"video-long": 3}, bad)
    log: list[Record] = []
    tasks = sample.draw(SEED, PLAN, frames, write, log.append, slots=(24, 30))
    assert len(tasks) == 7
    assert frames.opened == ["video-long", R8_RESERVE]
    assert by_slot(log)[:5] == [
        (24, 1, "video-long", "kept"),
        (25, 1, "video-long", "kept"),
        (26, 1, "video-long", "rejected"),
        (26, 2, R8_RESERVE, "kept"),
        (27, 1, R8_RESERVE, "kept"),
    ]
    more: list[Record] = []
    again = Frames({"video-long": 3}, bad)
    resumed = sample.draw(SEED, PLAN, again, write, more.append, restored=log[:3], slots=(24, 30))
    assert resumed == tasks and more == log[3:]


def test_t1_data_slots_take_the_other_order_when_one_runs_out() -> None:
    frames = Frames({"xlsx": 2})
    log: list[Record] = []
    tasks = sample.draw(SEED, PLAN, frames, write, log.append, slots=(9, 16))
    assert len(tasks) == 8
    pools = [(e["ordinal"], e["pool"], e.get("shortfall_from")) for e in log]
    assert pools[:4] == [
        (9, "csv", None),
        (10, "xlsx", None),
        (11, "csv", None),
        (12, "xlsx", None),
    ]
    assert pools[5] == (14, "csv", "xlsx")
    assert all(e["attempt"] == 1 for e in log)


def test_a_t1_catalogue_failure_pauses_without_a_rejection() -> None:
    class Timeout(Frames):
        def stream(self, family: str, rng: random.Random) -> Iterator[Candidate]:
            if family == "xlsx":
                raise Reject("transfer failed while online (curl exit 28)")
            yield from super().stream(family, rng)

    log: list[Record] = []
    with pytest.raises(PoolError, match=r"T1 xlsx catalogue failed.*same seed"):
        sample.draw(SEED, PLAN, Timeout(), write, log.append, slots=(9, 16))
    assert by_slot(log) == [(9, 1, "csv", "kept")]


def test_reserve_names_join_the_t1_uniqueness_frame(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    live = source(tmp_path)
    reserve = [
        Candidate(f"https://youtu.be/{i}", "video", title=f"Talk {i}", publisher="P", year="2020")
        for i in range(2)
    ]
    monkeypatch.setitem(pools._RESERVES, R8_RESERVE, lambda index, rng, freeze: iter(reserve))
    assert [c.url for c in live.stream(R8_RESERVE, random.Random(1))] == [c.url for c in reserve]
    assert [n.title for n in live.frame_names("https://youtu.be/0")] == ["Talk 1"]


def _manifest(path: Path, meta: Record, slots: Any, prior: list[Record]) -> None:
    sample._write_manifest(path, meta, slots, prior, write=True)


def test_manifest_records_a_new_slice_and_lets_an_unsliced_part_resume(tmp_path: Path) -> None:
    meta: Record = {"seed": SEED, "plan": {"T1": list(B3["T1"])}, "design": "b3"}
    fresh = tmp_path / "fresh" / "draw.json"
    _manifest(fresh, meta, (9, 16), [])
    assert json.loads(fresh.read_bytes())["slots"] == [9, 16]
    _manifest(fresh, meta, (9, 16), [])
    for other in (None, (1, 8)):
        with pytest.raises(ValueError, match="separate private directory"):
            _manifest(fresh, meta, other, [])

    old = tmp_path / "old" / "draw.json"
    _manifest(old, meta, None, [])
    before = old.read_bytes()
    _manifest(old, meta, (1, 8), [{"ordinal": 1}, {"ordinal": 3}])
    assert old.read_bytes() == before
    with pytest.raises(ValueError, match="outside --slots"):
        _manifest(old, meta, (1, 8), [{"ordinal": 9}])


def kept(n: int, family: str, i: int, attempt: int = 1) -> Record:
    url = f"https://draw.example/{family}/{i}"
    task = {"id": f"T1-{n:02d}", "row": "T1", "url": url}
    event = {"row": "T1", "ordinal": n, "attempt": attempt, "pool": family}
    return event | {"decision": "kept", "reason": "verified and screened", "task": task}


def rejected(n: int, family: str, attempt: int) -> Record:
    event = {"row": "T1", "ordinal": n, "attempt": attempt, "pool": family}
    return event | {"decision": "rejected", "reason": "too few PDF pages"}


# A part begun on the old code: two OSTI candidates journaled in slot 2 (as p9's journal was).
BEGUN = [kept(1, "nist-sp", 0), rejected(2, "osti", 1), kept(2, "osti", 1, attempt=2)]


def test_t1_closes_its_osti_order_after_the_journaled_osti_candidates() -> None:
    log: list[Record] = []
    frames = Frames()
    tasks = sample.draw(SEED, PLAN, frames, write, log.append, restored=BEGUN, slots=(1, 8))
    assert len(tasks) == 8 and tasks[1]["url"] == "https://draw.example/osti/1"
    osti_slots = [(e["ordinal"], e["attempt"], e["pool"]) for e in log if e["ordinal"] in {5, 8}]
    assert osti_slots == [(5, 1, OSTI_LONG), (8, 1, OSTI_LONG)]
    assert not any(e["pool"] == "osti" for e in log)
    # Each later resume counts the same two OSTI events, wherever it stops.
    journal = BEGUN + log
    for cut in range(len(BEGUN), len(journal)):
        more: list[Record] = []
        again = sample.draw(
            SEED, PLAN, Frames(), write, more.append, restored=journal[:cut], slots=(1, 8)
        )
        assert again == tasks and journal[:cut] + more == journal
    # A part stopped after one more live OSTI rejection closes after three.
    later = [*BEGUN, kept(3, "scotus", 0), kept(4, "nist-sp", 1), rejected(5, "osti", 1)]
    more = []
    sample.draw(SEED, PLAN, Frames(), write, more.append, restored=later, slots=(1, 8))
    assert (more[0]["ordinal"], more[0]["attempt"], more[0]["pool"]) == (5, 2, OSTI_LONG)


def test_t1_court_slots_continue_into_the_court_reserve_then_the_osti_reserve() -> None:
    frames = Frames({"scotus": 0, SCOTUS_RESERVE: 1})
    log: list[Record] = []
    sample.draw(SEED, PLAN, frames, write, log.append, slots=(1, 8))
    court = [(e["ordinal"], e["attempt"], e["pool"], e.get("shortfall_from")) for e in log]
    assert [c for c in court if c[0] in {3, 6}] == [
        (3, 1, SCOTUS_RESERVE, None),
        (6, 1, OSTI_LONG, "scotus"),
    ]
    assert not any(e.get("shortfall_from") for e in log if e["ordinal"] != 6)


def test_t1_reserve_candidates_keep_the_name_rules() -> None:
    unnamed = Candidate("https://draw.example/osti-long/x", "pdf")
    twins = [Frames.make(OSTI_LONG, i, title="Same report") for i in (1, 2)]
    good = Frames.make(OSTI_LONG, 3)
    rest = [Frames.make(OSTI_LONG, i) for i in range(4, 8)]
    frames = Frames(lists={OSTI_LONG: [unnamed, *twins, good, *rest]})
    log: list[Record] = []
    tasks = sample.draw(SEED, PLAN, frames, write, log.append, slots=(1, 8))
    reserve = [(e["ordinal"], e["decision"], e["reason"]) for e in log if e["pool"] == OSTI_LONG]
    assert reserve[:4] == [
        (2, "rejected", "document name incomplete"),
        (2, "kept", "verified and screened"),
        (5, "rejected", "document name is not unique"),
        (5, "kept", "verified and screened"),
    ]
    assert (tasks[1]["url"], tasks[4]["url"]) == (twins[0].url, good.url)


def test_osti_reserve_names_join_the_t1_uniqueness_frame(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    live = source(tmp_path)
    reports = [Frames.make(OSTI_LONG, i) for i in range(2)]
    monkeypatch.setitem(pools._RESERVES, OSTI_LONG, lambda index, rng, freeze: iter(reports))
    assert list(live.stream(OSTI_LONG, random.Random(1))) == reports
    assert live.frame_names(reports[0].url) == [DocumentName("osti-long 1", "P", "2020")]
