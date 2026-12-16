import os
import stat
from pathlib import Path

import pytest

from hearth.config import daemon_paths
from hearth.config.daemon_paths import paths
from hearth.daemon import lifecycle
from hearth.daemon.sockets import bind_listener, unlink_owned
from tests.support.platform import needs_symlinks, posix_modes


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


@posix_modes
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


@needs_symlinks
def test_a_planted_socket_directory_is_refused(deep_home: Path, tmp_path: Path) -> None:
    directory = paths().socket.parent
    directory.parent.mkdir(parents=True, exist_ok=True)
    directory.symlink_to(tmp_path)
    try:
        with pytest.raises(lifecycle.DaemonUnavailable, match="not a directory owned"):
            lifecycle._prepare_lock()
    finally:
        directory.unlink()


@needs_symlinks
def test_relative_home_spellings_select_the_same_deep_socket(
    deep_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    deep_home.mkdir(parents=True)
    alias = tmp_path / "linked-parent"
    alias.symlink_to(deep_home.parent, target_is_directory=True)
    # Keep the configured symlink in the socket identity, as for an absolute HEARTH_HOME.
    home = alias / deep_home.name / ("long-name-" * 12)
    monkeypatch.setenv("HEARTH_HOME", str(home))
    expected = paths()
    assert expected.home == home
    # Only a Unix socket has a length limit and moves out of a deep home.
    assert (expected.socket.parent == expected.home / "run") == daemon_paths.uses_loopback()
    relative = home.relative_to(tmp_path)
    monkeypatch.setenv("HEARTH_HOME", str(relative))
    assert paths().socket == expected.socket
    (tmp_path / "other").mkdir()
    monkeypatch.setenv("HEARTH_HOME", str(Path("other") / ".." / relative))
    assert paths().socket == expected.socket
    assert paths().home == home


@needs_symlinks
def test_registered_home_selects_the_socket_of_a_symlinked_home(
    deep_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hearth.setup import agents as setup_agents  # noqa: PLC0415

    deep_home.mkdir(parents=True)
    alias = tmp_path / "linked-parent"
    alias.symlink_to(deep_home.parent, target_is_directory=True)
    home = alias / deep_home.name / ("long-name-" * 12)
    monkeypatch.setenv("HEARTH_HOME", str(home))
    users_socket = paths().socket
    entry = setup_agents._entry(setup_agents.Agent("Codex", tmp_path / "unused"))
    registered = entry["env"]
    assert isinstance(registered, dict)
    monkeypatch.setenv("HEARTH_HOME", registered["HEARTH_HOME"])
    assert paths().socket == users_socket
