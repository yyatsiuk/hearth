"""Tracked test paths name their subjects, and source comments explain the code."""

import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
NAME_PART = re.compile(r"(?:^|[/_.-])(?:review\d*|round[-_ ]?\d+|wave_two)(?=$|[/_.-])", re.I)
WORDING = re.compile(
    r"the[ ]brief|review(?:er| \d)|(?<![a-z])round[- ]?\d|wave[ ](?:two|2)\b", re.I
)

# These literals describe customer feedback in a fixture or are patterns in another guard.
ALLOWED = {
    "tests/unit/engine/test_key_value_rows.py": re.compile(r"[R]eviewer name:|Top [R]eviewer"),
    "tests/unit/test_repo_rules.py": re.compile(r"\{_APOS\}s [r]eviewer\||\|[r]eviewer\{_APOS\}s"),
}


@pytest.fixture(scope="module")
def tracked() -> list[str]:
    if not (ROOT / ".git").exists():
        pytest.skip("requires a git checkout")
    paths = subprocess.check_output(
        ["git", "ls-files", "-z", "--", "src", "tests", "evals", "scripts"],
        cwd=ROOT,
    )
    return paths.decode().split("\0")[:-1]


def test_paths_name_the_test_subject(tracked: list[str]) -> None:
    found = [name for name in tracked if name.startswith("tests/") and NAME_PART.search(name)]
    assert not found, "\n" + "\n".join(found)


def test_source_wording(tracked: list[str]) -> None:
    found = []
    for name in tracked:
        path = ROOT / name
        if path.suffix not in {".py", ".yaml", ".yml", ".txt"}:
            continue
        allowed = ALLOWED.get(name)
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if WORDING.search(allowed.sub("", line) if allowed else line):
                found.append(f"{name}:{number}")
    assert not found, "\n" + "\n".join(found)
