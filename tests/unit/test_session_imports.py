"""The whole client, including recovery and error rendering, must survive an in-place update."""

import subprocess
import sys

import pytest

pytestmark = pytest.mark.slow


def test_loaded_session_imports_no_more_hearth_modules() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "tests.support.session_imports"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
        encoding="utf-8",
    )
    assert result.returncode == 0, result.stdout + result.stderr
