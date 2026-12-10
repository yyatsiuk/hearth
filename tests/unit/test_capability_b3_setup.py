"""The benchmark 3 home turns fallback off and only prints the browser command."""

from pathlib import Path

import pytest
from evals.capability.b3_setup import CHROME, HOME, access_command, write_home


def test_home_disables_fallback_and_leaves_policy_outside(tmp_path: Path) -> None:
    write_home(tmp_path / "home")
    text = (tmp_path / "home" / "config.toml").read_text()
    assert "enabled = false" in text
    assert "fallback" in text
    assert "min_interval_s = 21" in text
    assert 'searxng_url = "http://127.0.0.1:18182"' in text
    assert not (tmp_path / "home" / "policy.toml").exists()


def test_refuses_the_owner_hearth_directory() -> None:
    with pytest.raises(ValueError, match=r"~/\.hearth"):
        write_home(Path.home() / ".hearth" / "capability-b3")


def test_access_command_names_the_bench_home_and_chrome_dir() -> None:
    command = access_command(Path("/bench/runtime/.venv/bin/hearth"), HOME, CHROME)
    assert "browser access on" in command
    assert "--chrome-user-data-dir" in command
    assert "Library/Application Support/Google/Chrome" in command
    assert str(HOME) in command
    assert "HEARTH_HOME=" in command
