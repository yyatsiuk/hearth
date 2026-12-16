"""Finding the person's Linux desktop from a daemon that was started without it."""

import os
import socket
from collections.abc import Iterator
from pathlib import Path

import pytest

from hearth.system import desktop
from tests.support.platform import posix_shell

pytestmark = posix_shell


@pytest.fixture
def wayland(monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A runtime folder that holds a Wayland socket, and an environment that names nothing."""
    for name in desktop._SESSION:
        monkeypatch.delenv(name, raising=False)
    folder = Path(f"/tmp/ht-{os.getpid()}")  # a socket path must be short
    folder.mkdir()
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(folder / "wayland-0"))
        yield folder
    (folder / "wayland-0").unlink()
    folder.rmdir()


def _systemctl(folder: Path, monkeypatch: pytest.MonkeyPatch, listing: str) -> None:
    program = folder / "systemctl"
    program.write_text(f"#!/bin/sh\ncat <<'END'\n{listing}\nEND\n", encoding="utf-8")
    program.chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}/usr/bin:/bin")


def test_the_desktop_in_the_environment_is_used(
    wayland: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(wayland))
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    assert desktop.session_environment() == dict(os.environ)


def test_systemd_names_the_desktop_for_a_daemon_started_without_it(
    wayland: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(wayland))
    listing = "WAYLAND_DISPLAY=wayland-0\nXAUTHORITY=$'/odd\\x20path'\nLD_PRELOAD=/not/wanted.so"
    _systemctl(tmp_path, monkeypatch, listing)
    found = desktop.session_environment()
    assert found is not None and found["WAYLAND_DISPLAY"] == "wayland-0"
    assert "LD_PRELOAD" not in found and "XAUTHORITY" not in found


def test_a_display_that_is_gone_is_not_a_desktop(
    wayland: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _systemctl(tmp_path, monkeypatch, "DISPLAY=:987654")
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(wayland))
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-7")
    assert desktop.session_environment() is None


def test_a_display_forwarded_by_ssh_counts(wayland: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DISPLAY", "localhost:10.0")
    assert desktop.session_environment() is not None
