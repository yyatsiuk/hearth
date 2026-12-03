import os
from pathlib import Path

from hearth.engine.browser.shots import KEEP_S, prune


def _folder(root: Path, name: str, age_s: float, size: int, now: float) -> Path:
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "00-page.png").write_bytes(b"x" * size)
    os.utime(folder, (now - age_s, now - age_s))
    return folder


def test_screenshots_keep_a_week_within_the_size_budget(tmp_path: Path, monkeypatch) -> None:
    now = 2_000_000_000.0
    monkeypatch.setattr("hearth.engine.browser.shots.MAX_BYTES", 1500)
    stale = _folder(tmp_path, "stale", KEEP_S + 60, 10, now)
    oldest = _folder(tmp_path, "oldest", 300, 1000, now)
    newest = _folder(tmp_path, "newest", 10, 1000, now)
    prune(tmp_path, now)
    assert not stale.exists()
    assert not oldest.exists() and newest.exists()  # the oldest goes first when over budget
