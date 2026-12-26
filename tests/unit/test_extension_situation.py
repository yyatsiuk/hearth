"""The extension's account of its own situation, run in Node with Chrome's APIs stubbed."""

import shutil
import subprocess

import pytest


def test_problem_fields_attempts_and_welcome() -> None:
    if not shutil.which("node"):
        pytest.skip("The extension test requires Node")
    probe = subprocess.run(
        ["node", "tests/support/connected_situation.mjs"],
        capture_output=True,
        encoding="utf-8",
        check=False,
    )
    assert probe.returncode == 0, probe.stderr
