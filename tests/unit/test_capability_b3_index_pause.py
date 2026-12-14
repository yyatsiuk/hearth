"""A failed index lookup in full R2, R6 or T1 pauses the draw instead of costing an attempt."""

import random
from collections.abc import Iterator

import pytest
from evals.capability import sample
from evals.capability.design_b3 import B3, OSTI_LONG, SCOTUS_RESERVE
from evals.capability.find_b3 import dial_for
from evals.capability.network import PoolError, Reject
from evals.capability.pools_index import Candidate
from evals.capability.tasks import Record

SEED = "0123456789abcdef"
KINDS = {
    "nist-sp": "nist-detail",
    "osti": "pdf",
    "scotus": "pdf",
    "csv": "csv",
    "xlsx": "xlsx",
    "wikipedia": "page",
    "video-long": "video",
    # Full T1 draws its OSTI slots from the OSTI reserve once its journaled OSTI order closes.
    OSTI_LONG: "pdf",
    SCOTUS_RESERVE: "pdf",
}


class Frames:
    def __init__(self, fail: str = "") -> None:
        self.fail = fail

    def stream(self, family: str, rng: random.Random) -> Iterator[Candidate]:
        if self.fail == family:
            raise Reject("transfer failed while online (curl exit 28)")
        for i in rng.sample(range(1000), 40):
            yield Candidate(
                f"https://draw.example/{family}/{i}",
                KINDS.get(family, family),
                title=f"{family} {i}",
                publisher="Example",
                year="2025",
            )

    def check(self, url: str) -> None:
        pass

    def headings(self, url: str) -> Record:
        raise AssertionError("unexpected page lookup")

    def capture(
        self, row: str, n: int, c: Candidate, rng: random.Random, *, tier: str | None = None
    ) -> tuple[str, Record]:
        assert tier == "very hard"
        return c.url, {"source_row": dial_for(c.kind)}

    def kept(self, task: Record) -> None:
        pass


def write(row: str, n: int, url: str, evidence: Record, rng: random.Random, **kw: object) -> Record:
    if row == "T1":
        assert evidence["document_label"]
    return {"id": f"{row}-{n:02d}", "row": row, "url": url, "dial": evidence["source_row"]}


@pytest.mark.parametrize(
    ("row", "family"), [("R2", "nist-sp"), ("R6", "docs"), ("T1", "csv"), ("T1", "video-long")]
)
def test_failed_index_lookup_never_consumes_an_attempt(row: str, family: str) -> None:
    events: list[Record] = []
    plan = sample.rows_of(B3, row, "b3")
    with pytest.raises(PoolError, match="retry with the same seed"):
        sample.draw(SEED, plan, Frames(family), write, events.append)
    assert all(e["decision"] == "kept" and e["pool"] != family for e in events)
