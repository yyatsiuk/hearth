import logging
import stat
from pathlib import Path

import pytest

from hearth.config import DaemonSettings
from hearth.daemon import lifecycle
from hearth.daemon.logging import configure_logging
from tests.support.platform import posix_modes

pytestmark = posix_modes


def test_current_and_rotated_logs_are_private(tmp_path: Path) -> None:
    path = tmp_path / "hearthd.jsonl"
    path.touch(mode=0o644)
    logger = configure_logging(path, DaemonSettings(log_max_bytes=100))
    for _ in range(4):
        logger.info({"operation": "diagnostic", "event": "synthetic rotation test"})
    for handler in logging.getLogger().handlers:
        handler.flush()
    assert len(tuple(tmp_path.glob("hearthd.jsonl*"))) > 1
    assert all(
        stat.S_IMODE(file.stat().st_mode) == 0o600 for file in tmp_path.glob("hearthd.jsonl*")
    )


def test_spawn_stderr_is_private(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class Process:
        def wait(self) -> int:
            return 0

    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    monkeypatch.setattr(lifecycle.subprocess, "Popen", lambda *args, **kwargs: Process())
    lifecycle._spawn()
    assert stat.S_IMODE(lifecycle.paths().stderr_file.stat().st_mode) == 0o600
