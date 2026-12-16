import os
import stat
from contextlib import closing
from pathlib import Path

import pytest

from hearth.cache import maintenance as cache_maintenance
from hearth.cache.store import SQLiteCache
from hearth.config import Settings
from hearth.engine.http_first.record import HostRecords
from hearth.fallback.credits import CreditLedger
from hearth.setup import doctor
from tests.support.platform import needs_symlinks, posix_modes


def cache_modes(path: Path) -> dict[str, int]:
    return {p.name: stat.S_IMODE(p.stat().st_mode) for p in path.parent.glob("cache.db*")}


@posix_modes
async def test_cache_and_sqlite_sidecars_are_private_on_creation_and_restart(
    tmp_path: Path,
) -> None:
    path = tmp_path / "cache.db"
    cache = SQLiteCache(path)
    # Hold SQLite open so its live WAL and shared-memory files can be inspected.
    with closing(cache._connect()) as db:
        db.execute("INSERT INTO searches VALUES ('k', 'q', 1, 100)")
        db.commit()
        await cache.maintain()
        files = {
            path.name + suffix: 0o600 for suffix in ("", "-wal", "-shm", ".writers", ".maintenance")
        }
        assert cache_modes(path) == files
        for name in files:
            (tmp_path / name).chmod(0o644)
        reopened = SQLiteCache(path)
        assert cache_modes(path) == files
        await reopened.close()
    await cache.close()


@posix_modes
@pytest.mark.parametrize("first", ["host", "ledger"])
async def test_auxiliary_home_user_can_create_the_private_database_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, first: str
) -> None:
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    if first == "host":
        assert HostRecords().counts() == (0, 0)
    else:
        assert (await CreditLedger().usage()).calls == 0
    assert cache_modes(tmp_path / "cache.db")["cache.db"] == 0o600


@posix_modes
@needs_symlinks
@pytest.mark.parametrize("suffix", ["", "-wal", "-shm", ".writers", ".maintenance"])
def test_cache_preparation_refuses_symlinks(tmp_path: Path, suffix: str) -> None:
    path = tmp_path / "cache.db"
    target = tmp_path / "target"
    target.write_text("outside the cache", encoding="utf-8")
    target.chmod(0o644)
    (tmp_path / ("cache.db" + suffix)).symlink_to(target)
    with pytest.raises(OSError):
        SQLiteCache(path)
    assert target.read_text(encoding="utf-8") == "outside the cache"
    assert stat.S_IMODE(target.stat().st_mode) == 0o644


@needs_symlinks
@pytest.mark.parametrize("lock", ["writers", "maintenance"])
def test_lock_open_refuses_a_substituted_symlink(tmp_path: Path, lock: str) -> None:
    path = tmp_path / "cache.db"
    SQLiteCache(path)
    target = tmp_path / "other"
    target.touch()
    path.with_suffix(".db." + lock).symlink_to(target)
    acquire = cache_maintenance.writing if lock == "writers" else cache_maintenance.maintenance_turn
    with pytest.raises(OSError), acquire(path):
        pytest.fail("opened symlink")


async def test_doctor_reports_an_unusable_cache_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    (tmp_path / "cache.db").mkdir()
    settings = Settings()
    assert not (await doctor._credit_check(settings)).passed
    assert "could not be read" in doctor._http_first_check(settings).detail


@posix_modes
def test_first_lock_open_preserves_owner_access_under_a_restrictive_umask(tmp_path: Path) -> None:
    path = tmp_path / "cache.db"
    previous = os.umask(0o777)
    try:
        cache = SQLiteCache(path)
        for _ in range(2):
            with (
                cache_maintenance.writing(cache.path),
                cache_maintenance.maintenance_turn(cache.path) as owns,
            ):
                assert owns
    finally:
        os.umask(previous)
    assert set(cache_modes(path).values()) == {0o600}
