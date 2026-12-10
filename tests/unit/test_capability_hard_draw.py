"""Benchmark 2 strata on invented sources; benchmark 1's draws and fingerprints stay byte-identical."""

import hashlib
import json
from functools import partial
from pathlib import Path

from evals.capability import overlap
from evals.capability.authors import prepare
from evals.capability.fixture import SEED, FixtureModels, FixtureSource
from evals.capability.refresh import fingerprint
from evals.capability.sample import PILOT, draw
from evals.capability.tasks import Record, Task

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
