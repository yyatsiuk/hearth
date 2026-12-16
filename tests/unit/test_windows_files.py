"""The Windows form of locks, rotation and refusals, run on any system.

Only pure Python logic sees the injected platform; no test fakes a system call that the
platform decides.
"""

import errno
import json
import logging
import sys
import tempfile
import time
from datetime import date
from pathlib import Path

import pytest

from hearth.config import Settings
from hearth.config.daemon_paths import paths as daemon_paths
from hearth.connected_browser import install as connected_install
from hearth.daemon.logging import PrivateRotatingFileHandler
from hearth.engine.table import store as table_store
from hearth.output.paths import allowed_roots
from hearth.reading import report as read_report
from hearth.system import directories, files
from hearth.unlock.session import display_problem
from tests.support.platform import WINDOWS


def _handler(path: Path) -> PrivateRotatingFileHandler:
    handler = PrivateRotatingFileHandler(path, maxBytes=200, backupCount=2, encoding="utf-8")
    handler.windows = True
    return handler


def _emit(handler: logging.Handler, text: str) -> None:
    handler.emit(logging.LogRecord("t", logging.INFO, __file__, 1, text, None, None))


def _hold_log(monkeypatch: pytest.MonkeyPatch, log: Path) -> list[Path]:
    """Make renaming the log fail the way Windows does while a reader has it open."""
    real = Path.replace
    refused: list[Path] = []

    def replace(self: Path, target: str | Path) -> Path:
        if self == log:
            refused.append(self)
            raise PermissionError(errno.EACCES, "in use", str(self))
        return real(self, target)

    monkeypatch.setattr(Path, "replace", replace)
    return refused


def test_a_log_held_by_a_reader_keeps_every_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    log = tmp_path / "hearthd.jsonl"
    handler = _handler(log)
    (tmp_path / "hearthd.jsonl.1").write_text("old one\n", encoding="utf-8")
    refused = _hold_log(monkeypatch, log)
    lines = [f"record {index} " + "x" * 40 for index in range(12)]
    for line in lines:
        _emit(handler, line)
    handler.close()
    assert log.read_text(encoding="utf-8").splitlines() == lines
    assert len(refused) == 1  # one try; the rest wait for the retry time
    assert (tmp_path / "hearthd.jsonl.1").read_text(encoding="utf-8") == "old one\n"
    assert not (tmp_path / "hearthd.jsonl.2").exists()
    assert capsys.readouterr().err == ""


def test_rotation_is_tried_again_after_the_wait(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = tmp_path / "hearthd.jsonl"
    handler = _handler(log)
    with monkeypatch.context() as held:
        _hold_log(held, log)
        for index in range(6):
            _emit(handler, f"before {index} " + "x" * 40)
    assert not (tmp_path / "hearthd.jsonl.1").exists()
    handler._retry_at = 0.0
    _emit(handler, "after")
    handler.close()
    assert "before 0" in (tmp_path / "hearthd.jsonl.1").read_text(encoding="utf-8")
    assert log.read_text(encoding="utf-8") == "after\n"


def test_posix_rotation_does_not_probe_or_wait(tmp_path: Path) -> None:
    log = tmp_path / "hearthd.jsonl"
    handler = PrivateRotatingFileHandler(log, maxBytes=100, backupCount=1, encoding="utf-8")
    handler.windows = False
    for index in range(4):
        _emit(handler, f"line {index} " + "x" * 40)
    handler.close()
    assert (tmp_path / "hearthd.jsonl.1").exists()
    assert not (tmp_path / "hearthd.jsonl.probe").exists()


def test_tmp_is_an_output_root_only_off_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = Settings()
    monkeypatch.setattr(tempfile, "gettempdir", lambda: "/daemon/temp")  # on Linux it is /tmp
    assert (Path("/tmp") in allowed_roots(".", settings)) is not WINDOWS
    monkeypatch.setattr(sys, "platform", "win32")
    assert Path("/tmp") not in allowed_roots(".", settings)
    # The daemon points TEMP at its own folder; an agent means the one from before.
    monkeypatch.setenv(files.USER_TEMP, "/pages/temp")
    assert Path("/pages/temp") in allowed_roots(".", settings)


def test_unlock_and_connected_browser_say_what_they_need(monkeypatch: pytest.MonkeyPatch) -> None:
    settings, where = Settings(), daemon_paths()
    monkeypatch.setattr(sys, "platform", "win32")
    assert "needs macOS" in str(display_problem(settings))
    with pytest.raises(ValueError, match="needs macOS or Linux; Windows is not supported"):
        connected_install.install(where)


def test_windows_leaves_a_pinned_table_entry_for_later(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def held(path: object) -> None:
        raise PermissionError(errno.EACCES, "in use")

    entry = tmp_path / "entry"
    with monkeypatch.context() as system:
        system.setattr(files.shutil, "rmtree", held)
        system.setattr(sys, "platform", "linux")
        with pytest.raises(PermissionError):
            table_store._discard(entry)
        system.setattr(sys, "platform", "win32")
        started = time.monotonic()
        assert table_store._discard(entry) is False
        assert time.monotonic() - started < 1  # it runs on the event loop


@pytest.mark.parametrize("form", ["system", "windows"])
def test_a_link_or_folder_named_like_a_daily_file_is_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, form: str
) -> None:
    if form == "windows":
        monkeypatch.setattr(directories, "_opened", directories.PathDirectory)
    target = tmp_path / "private"
    target.write_text(json.dumps({"start": "2026-11-20T00:00:00+00:00"}) + "\n", encoding="utf-8")
    logs = tmp_path / "logs"
    (logs / "reads" / "reads-2026-11-21.jsonl").mkdir(parents=True)
    (logs / "reads" / "reads-2026-11-20.jsonl").symlink_to(target)
    window = read_report._Window(since=date(2026, 11, 1), until=date(2026, 12, 1), site=None)
    result = read_report._read(logs, window, "day", False)
    assert result.skipped_files == 0 and result.totals["reads"] == 0
