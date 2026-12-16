"""The operator sees only a positively identified, abandoned hearth/test profile."""

import json
import os
from pathlib import Path
from unittest.mock import Mock

import psutil
import pytest

from hearth.daemon import processes
from hearth.daemon.processes import OwnedProcess, identify
from hearth.setup import doctor
from hearth.setup.stray_chrome import stray
from tests.support.platform import WINDOWS


def test_identify_requires_browser_executable_and_exact_flag(tmp_path: Path) -> None:
    process = Mock(spec=psutil.Process)
    profile = tmp_path / "profile with spaces"
    process.exe.return_value = "/opt/chrome"
    process.cmdline.return_value = ["chrome", f"--user-data-dir={profile}"]
    assert identify(process) == OwnedProcess(process, profile.resolve(), "Chrome")
    process.cmdline.return_value.append("--type=renderer")
    assert identify(process) is None
    process.cmdline.return_value = ["chrome", "-c", f"echo --user-data-dir={profile}"]
    assert identify(process) is None
    process.exe.return_value = "/bin/sh"
    process.cmdline.return_value = ["chrome", f"--user-data-dir={profile}"]
    assert identify(process) is None
    process.exe.return_value = "/opt/custom-browser"
    custom = Path("/opt/custom-browser")
    assert identify(process, custom) == OwnedProcess(process, profile.resolve(), "Chrome", custom)


def test_doctor_excludes_live_owner_and_other_roots(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "chrome"
    profile = root / "hearth-owned"
    profile.mkdir(parents=True)
    marker = profile / "hearth-owner.json"
    proc = psutil.Process()
    item = OwnedProcess(proc, profile, "Chrome")
    marker.write_text(json.dumps({"pid": os.getpid()}), encoding="utf-8")
    assert not stray(item, root)
    marker.write_text('{"pid": 999999999}', encoding="utf-8")
    assert stray(item, root)
    other = OwnedProcess(proc, Path("/opt/unrelated/chrome/hearth-owned"), "Chrome")
    assert not stray(other, root)
    assert not stray(OwnedProcess(proc, profile.with_name("Default"), "Chrome"), root)
    monkeypatch.setattr(doctor, "stray_pids", lambda *_: (321, 456))
    check = doctor._stray_check()
    assert check.warning
    assert check.detail == (
        "To end: Stop-Process -Id 321,456" if WINDOWS else "To end: kill -TERM 321 456"
    )


def test_windows_waits_for_a_browser_that_hides_its_arguments_while_it_exits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # psutil reports "access denied" for a process that is going away, and a daemon that
    # could not end its browser reports a failed stop.
    process = Mock(spec=psutil.Process)
    process.cmdline.side_effect = psutil.AccessDenied(321)
    browser = OwnedProcess(process, tmp_path, "Chrome")
    waited = []

    def wait_procs(procs: list[psutil.Process], timeout: float) -> tuple[object, list[object]]:
        waited.extend(procs)
        return procs, []

    monkeypatch.setattr(processes.psutil, "wait_procs", wait_procs)
    monkeypatch.setattr(processes.sys, "platform", "darwin")
    with pytest.raises(psutil.AccessDenied):
        processes.terminate([browser])
    monkeypatch.setattr(processes.sys, "platform", "win32")
    processes.terminate([browser])
    assert waited == [process]
    process.terminate.assert_not_called()


def test_identify_requires_exact_current_or_legacy_daemon_arguments(tmp_path: Path) -> None:
    process = Mock(spec=psutil.Process)
    process.exe.return_value = "/usr/bin/python3"
    daemon = ["-m", "hearth.daemon", "--home", str(tmp_path)]
    for flags in ([], ["-P"]):
        process.cmdline.return_value = ["python3", *flags, *daemon]
        assert identify(process) == OwnedProcess(process, tmp_path.resolve(), "hearth daemon")
    for args in (["-c", *daemon], ["-P", *daemon, "extra"], ["-P", "-P", *daemon]):
        process.cmdline.return_value = ["python3", *args]
        assert identify(process) is None
