"""State hearth creates under $HEARTH_HOME is owner-only; paths a user names keep normal modes."""

import os
import stat
from collections.abc import Iterator
from pathlib import Path

import pytest

from hearth.config.private_database import private_database
from hearth.config.private_files import private_directory, write_private_text
from hearth.daemon import __main__ as daemon_main
from hearth.engine.adapters import package_stats
from hearth.library.layout import write_meta
from hearth.offers.cars import inventory_hints
from tests.support.platform import posix_modes

pytestmark = posix_modes


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    path = tmp_path / "hearth-home"
    monkeypatch.setenv("HEARTH_HOME", str(path))
    old = os.umask(0o022)  # the usual default that made these files world-readable
    yield path
    os.umask(old)


def test_inventory_hints_database_and_its_folders_are_owner_only(home: Path) -> None:
    inventory_hints._database().close()
    assert _mode(home / "car-inventory-hints.sqlite3") == 0o600
    assert _mode(home) == 0o700


def test_package_stats_database_and_its_folders_are_owner_only(home: Path) -> None:
    package_stats._daily("https://registry.example/x")
    assert _mode(home / "package-stats.sqlite3") == 0o600
    assert _mode(home) == 0o700


def test_private_database_creates_every_missing_folder_owner_only(tmp_path: Path) -> None:
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o755)
    old = os.umask(0o022)
    try:
        path = private_database(shared / "a" / "b" / "state.sqlite3")
    finally:
        os.umask(old)
    assert _mode(path) == 0o600
    assert _mode(shared / "a") == 0o700 and _mode(shared / "a" / "b") == 0o700
    assert _mode(shared) == 0o755  # a folder that already existed is left as it was


def test_library_files_are_owner_only(home: Path) -> None:
    folder = home / "library" / "docs" / "site" / "guide"
    write_meta(folder, "https://docs.example/", 10, 2)
    assert _mode(folder / "mirror.json") == 0o600
    assert all(_mode(p) == 0o700 for p in (home / "library", folder))


def test_private_helpers_leave_existing_folders_and_modes_alone(tmp_path: Path) -> None:
    existing = tmp_path / "shared"
    existing.mkdir(mode=0o755)
    existing.chmod(0o755)
    private_directory(existing / "inner")
    assert _mode(existing) == 0o755 and _mode(existing / "inner") == 0o700
    target = existing / "f.txt"
    target.write_text("old", encoding="utf-8")
    target.chmod(0o644)
    write_private_text(target, "new")
    assert target.read_text(encoding="utf-8") == "new" and _mode(target) == 0o644
    fresh = existing / "g.txt"
    write_private_text(fresh, "x")
    assert _mode(fresh) == 0o600


def test_the_daemon_leaves_the_umask_and_an_existing_home_alone(home: Path) -> None:
    home.mkdir(mode=0o755)
    home.chmod(0o755)
    before = os.umask(0o022)
    daemon_main.prepare_home(home)
    assert os.umask(before) == 0o022 and _mode(home) == 0o755
    (home / "made-later.txt").write_text("x", encoding="utf-8")
    assert _mode(home / "made-later.txt") == 0o644  # a user's umask still decides ordinary files


def test_the_daemon_creates_a_missing_home_owner_only(tmp_path: Path) -> None:
    old = os.umask(0o022)
    try:
        daemon_main.prepare_home(tmp_path / "x" / "new-home")
    finally:
        os.umask(old)
    assert _mode(tmp_path / "x" / "new-home") == 0o700
