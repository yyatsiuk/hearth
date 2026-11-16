import os
import stat
from pathlib import Path

import pytest

from hearth.daemon import lifecycle
from hearth.daemon import paths as daemon_paths
from hearth.daemon.paths import paths
from hearth.daemon.sockets import bind_listener, unlink_owned


@pytest.fixture
def deep_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    # A home this deep puts "<home>/run/hearthd-<id>.sock" past the Unix socket path limit.
    home = tmp_path / ("nested-directory-" * 6) / "hearth"
    # Keep the fallback inside the short per-test home that conftest made, not the real /tmp.
    monkeypatch.setattr(daemon_paths, "SHORT_ROOT", Path(os.environ["HEARTH_HOME"]))
    monkeypatch.setenv("HEARTH_HOME", str(home))
    return home


def test_socket_stays_in_a_short_home() -> None:
    layout = paths()
    assert layout.socket.parent == layout.home / "run"


def test_deep_home_still_binds_its_socket(deep_home: Path) -> None:
    layout = paths()
    assert len(os.fsencode(layout.home / "run" / "hearthd-00000000.sock")) > 107
    os.close(lifecycle._prepare_lock())
    binding = bind_listener()
    try:
        assert deep_home not in layout.socket.parents
        assert layout.lock.parent == deep_home / "run"
        assert stat.S_IMODE(layout.socket.parent.stat().st_mode) == 0o700
    finally:
        binding.listener.close()
        unlink_owned(layout.socket, binding.identity)


def test_two_deep_homes_never_share_a_socket(deep_home: Path, monkeypatch) -> None:
    first = paths().socket
    monkeypatch.setenv("HEARTH_HOME", str(deep_home.parent / "other"))
    assert paths().socket != first


def test_a_planted_socket_directory_is_refused(deep_home: Path, tmp_path: Path) -> None:
    directory = paths().socket.parent
    directory.parent.mkdir(parents=True, exist_ok=True)
    directory.symlink_to(tmp_path)
    try:
        with pytest.raises(lifecycle.DaemonUnavailable, match="not a directory owned"):
            lifecycle._prepare_lock()
    finally:
        directory.unlink()
