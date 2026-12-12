import random
from datetime import date
from unittest.mock import Mock

from evals.capability.design_b3 import B3, B3_FIRST, B3_PILOT
from evals.capability.pools_index import Candidate, Index


def test_benchmark_3_js_pages_come_from_shared_then_tranco_never_pypi() -> None:
    index = Index(Mock(), date(2026, 12, 12))
    shared = [Candidate(f"https://news{i}.example/a", "shared", "s") for i in range(3)]
    tranco = [Candidate(f"https://site{i}.example/", "tranco", "t") for i in range(2)]
    pypi = [Candidate("https://pypi.org/project/x/", "pypi", "p")]
    index.__dict__.update(shared=shared, pypi=pypi)
    index.tranco = lambda: tranco  # type: ignore[method-assign]
    drawn = list(index.stream("js-web", random.Random(0)))
    assert {c.url for c in drawn[:3]} == {c.url for c in shared}
    assert {c.url for c in drawn[3:]} == {c.url for c in tranco}
    assert all("pypi.org" not in c.url for c in drawn)


def test_the_drawn_trial_keeps_its_frame_and_new_plans_use_js_web() -> None:
    assert B3_PILOT["R1"] == ("js",)
    assert set(B3["R1"]) == set(B3_FIRST["R1"]) == {"js-web"}
