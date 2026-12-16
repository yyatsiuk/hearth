"""Pin benchmark 1's five arm argument vectors before benchmark 3 adds names."""

import json
from pathlib import Path

from evals.capability.commands import ARMS, Pins, command

FIXTURE = Path(__file__).parent / "fixtures" / "capability_b1_argv.json"
PINS = Pins(
    "example-model",
    "low",
    "sha256:" + "ab" * 32,
    mode="live",
    network="capbench-shell-" + "cd" * 16,
)


def test_benchmark_1_arm_vectors_stay_byte_for_byte(monkeypatch):
    monkeypatch.setattr(
        "evals.capability.commands.machine_policy", lambda: Path("/policy/policy.toml")
    )
    # The pin records the argument vector, not this machine's home directory.
    monkeypatch.setattr("evals.capability.commands.CLAUDE", Path("/opt/bench/claude"))
    monkeypatch.setattr("evals.capability.commands.CODEX", Path("/opt/bench/codex"))
    expected = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert set(expected) == set(ARMS)
    for arm, vector in expected.items():
        actual = command(arm, Path("/bench/runtime"), Path("/bench/home"), PINS, "Read the page.")
        assert actual == vector
