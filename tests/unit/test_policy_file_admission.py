"""Policy readers reject special/oversized files and never stall async admission."""

import asyncio
import os
import subprocess
import sys
from pathlib import Path
from threading import Event

import pytest

from hearth.config import Settings, hearth_home
from hearth.config.policy_files import PolicyError, load_policy
from hearth.policy.gate import PolicyGate
from tests.support.platform import needs_symlinks, posix_only


@posix_only
@needs_symlinks
@pytest.mark.parametrize("layer", ["machine", "home"])
@pytest.mark.parametrize(
    "kind", ["fifo", "directory", "symlink", "symlink_fifo", "symlink_loop", "oversized"]
)
def test_policy_requires_a_small_regular_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, layer: str
) -> None:
    path = tmp_path / "machine-policy.toml"
    if layer == "home":
        monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
        path = tmp_path / "config.toml"
    path.unlink(missing_ok=True)
    if kind == "fifo":
        os.mkfifo(path)
    elif kind == "directory":
        path.mkdir()
    elif kind in {"symlink", "symlink_fifo"}:
        target = tmp_path / "target.toml"
        if kind == "symlink_fifo":
            os.mkfifo(target)
        else:
            target.write_text("", encoding="utf-8")
        path.symlink_to(target)
    elif kind == "symlink_loop":
        path.symlink_to(path)
    else:
        path.write_bytes(b"#" + b" " * (64 * 1024))
    # Bound the historical FIFO hang outside pytest's own process/event loop.
    script = """from hearth.config import Settings
from hearth.config.policy_files import PolicyError
import sys
try:
    Settings()
except PolicyError as exc:
    sys.stderr.write(str(exc))
    sys.exit(2)
"""
    try:
        result = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
            encoding="utf-8",
        )
    except subprocess.TimeoutExpired:
        pytest.fail("Policy reader hung on a non-regular file")
    assert result.returncode == 2, result.stdout + result.stderr
    assert str(path) in result.stderr
    assert ("64" if kind == "oversized" else "regular file") in result.stderr


def test_policy_accepts_exactly_64_kib(tmp_path: Path) -> None:
    path = tmp_path / "machine-policy.toml"
    path.write_bytes(b"#" + b" " * (64 * 1024 - 1))
    assert not load_policy(path, "machine", required=True).rules


@needs_symlinks
def test_policy_replaced_with_symlink_during_inspection_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "machine-policy.toml"
    original = Path.lstat
    swapped = False

    def swap_after_stat(candidate: Path) -> os.stat_result:
        nonlocal swapped
        result = original(candidate)
        if candidate == path and not swapped:
            swapped = True
            path.unlink()
            path.symlink_to(path)
        return result

    monkeypatch.setattr(Path, "lstat", swap_after_stat)
    with pytest.raises(PolicyError, match="regular file"):
        load_policy(path, "machine", required=True)


def test_every_change_of_the_policy_file_is_seen_without_resolving_its_path_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Each browser request asks many times: resolving both paths was 7% of the daemon's work.
    machine = tmp_path / "machine-policy.toml"
    home = hearth_home() / "config.toml"
    assert machine.is_file() and not home.exists()
    settings = Settings()

    with monkeypatch.context() as patch:
        patch.setattr(Path, "resolve", lambda *_, **__: pytest.fail("resolved the path again"))
        assert not settings.policy_files_changed()

        home.write_text("", encoding="utf-8")
        assert settings.policy_files_changed()
        home.unlink()
        assert not settings.policy_files_changed()

        edited = tmp_path / "edited.toml"
        edited.write_bytes(machine.read_bytes())
        edited.replace(machine)  # The same text in another file, as editors save.
        assert settings.policy_files_changed()
        machine.unlink()
        assert settings.policy_files_changed()


async def test_admission_reads_policy_off_the_event_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = PolicyGate(Settings())
    (tmp_path / "machine-policy.toml").write_text(
        '[[policy]]\nhost="example-forum.com"\ndeny=true\n', encoding="utf-8"
    )
    release = Event()
    started = asyncio.Event()
    loop = asyncio.get_running_loop()
    responsive: list[bool] = []
    original = Settings.reload_policy

    def slow_reload(settings: Settings) -> Settings:
        loop.call_soon_threadsafe(started.set)
        responsive.append(release.wait(0.5))
        return original(settings)

    monkeypatch.setattr(Settings, "reload_policy", slow_reload)
    admission = asyncio.create_task(gate.allows("https://example-forum.com/"))
    try:
        await asyncio.wait_for(started.wait(), timeout=10)
        release.set()
        assert not (await admission).allowed
        assert responsive == [True], "The reload blocked the event loop's heartbeat"
    finally:
        release.set()
        await admission
