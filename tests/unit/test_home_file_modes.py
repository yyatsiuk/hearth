"""State hearth creates under $HEARTH_HOME is owner-only: files 0600, directories 0700."""

import os
import stat
from pathlib import Path

import pytest

from hearth.cars import inventory_hints
from hearth.daemon import __main__ as daemon_main
from hearth.engine.adapters import package_stats


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "hearth-home"
    monkeypatch.setenv("HEARTH_HOME", str(path))
    old = os.umask(0o022)  # the usual default that made these files world-readable
    yield path
    os.umask(old)


def test_inventory_hints_database_is_owner_only(home: Path) -> None:
    inventory_hints._database().close()
    assert _mode(home / "car-inventory-hints.sqlite3") == 0o600


def test_package_stats_database_is_owner_only(home: Path) -> None:
    package_stats._daily("https://registry.example/x")
    assert _mode(home / "package-stats.sqlite3") == 0o600


def test_daemon_narrows_an_existing_home_and_new_files_are_private(home: Path) -> None:
    home.mkdir(mode=0o755)
    home.chmod(0o755)
    with daemon_main.private_state(home):
        assert _mode(home) == 0o700
        (home / "made-later.txt").write_text("x")
        (home / "made-dir").mkdir()
        assert _mode(home / "made-later.txt") == 0o600
        assert _mode(home / "made-dir") == 0o700
    # Outside the daemon the process umask is back, so a test's files are unaffected.
    (home / "after.txt").write_text("x")
    assert _mode(home / "after.txt") == 0o644
