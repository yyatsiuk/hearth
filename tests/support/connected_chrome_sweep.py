"""Reclaim the CDP-confirmed Chrome for Testing of an interrupted connected fixture."""

import json
import os
import re
import stat
import subprocess
import sys
from collections.abc import Container
from pathlib import Path

import psutil

from hearth.daemon.processes import profile_owner

_EXECUTABLE = "/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing"
_FLAG = "--hearth-fixture-instance="
_FLAGS = {"--remote-debugging-port=0", "--no-startup-window", "--use-mock-keychain"}
_PROFILE = re.compile(
    r"(?:/private)?/tmp/(?P<run>ht-run-[a-z0-9_]{8})/"
    r"(?P<fixture>hc[bckmuw]-[a-z0-9_]{8})/chrome-(?P=fixture)"
)


def fixture_launch(executable: str, argv: list[str]) -> tuple[Path, str] | None:
    args = argv[1:]
    if not executable.endswith(_EXECUTABLE) or not _FLAGS.issubset(args):
        return None
    if any(arg.startswith("--type=") for arg in args):
        return None
    profiles = [
        s.removeprefix("--user-data-dir=") for s in args if s.startswith("--user-data-dir=")
    ]
    nonces = [s.removeprefix(_FLAG) for s in args if s.startswith(_FLAG)]
    if len(profiles) != 1 or len(nonces) != 1 or not re.fullmatch("[a-f0-9]{32}", nonces[0]):
        return None
    if match := _PROFILE.fullmatch(profiles[0]):
        fixture = match["fixture"]
        return Path("/private/tmp") / match["run"] / fixture / ("chrome-" + fixture), nonces[0]
    return None


def recorded_orphan(
    pid: int,
    launch: tuple[Path, str] | None,
    owner: int | None,
    marker: object,
    live_pids: Container[int],
) -> bool:
    return (
        launch is not None
        and type(owner) is int
        and 1 < owner < 2**31
        and owner not in live_pids
        and isinstance(marker, dict)
        and type(marker.get("pid")) is int
        and marker == {"pid": pid, "nonce": launch[1]}
    )


def _private_record(path: Path) -> os.stat_result:
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_mode & 0o022
        or info.st_size > 256
    ):
        raise ValueError("Unusable fixture record")
    return info


def _stop_if_abandoned(process: psutil.Process, live_pids: Container[int]) -> None:
    if process.uids().real != os.getuid():
        return
    launch = fixture_launch(process.exe(), process.cmdline())
    if launch is None:
        return
    profile, _ = launch
    run = profile.parent.parent
    for directory in (run, profile.parent, profile):
        info = directory.lstat()
        if info.st_uid != os.getuid() or info.st_mode != (stat.S_IFDIR | 0o700):
            return
    instance = profile.parent / "hearth-connected-chrome.json"
    # Even an exact copy of the argv on a later, recycled PID postdates the driver's record.
    if process.create_time() >= _private_record(instance).st_mtime:
        return
    _private_record(run / "hearth-owner.json")
    owner = profile_owner(run)
    marker = json.loads(instance.read_text(encoding="utf-8"))
    if owner is None or not recorded_orphan(process.pid, launch, owner, marker, live_pids):
        return
    if not psutil.pid_exists(owner):
        process.terminate()  # psutil rechecks PID reuse immediately before the signal.


def sweep() -> None:
    if sys.platform != "darwin":
        return
    listing = subprocess.run(
        ["/bin/ps", "-axo", "pid,command"], capture_output=True, timeout=5, check=True
    )
    live_pids: set[int] = set()
    candidates: list[int] = []
    for line in listing.stdout.decode(errors="replace").splitlines():
        fields = line.split(maxsplit=1)
        if len(fields) == 2 and fields[0].isdigit():
            pid = int(fields[0])
            live_pids.add(pid)
            if _EXECUTABLE + " " in fields[1] and _FLAG in fields[1]:
                candidates.append(pid)
    for pid in candidates:
        try:
            _stop_if_abandoned(psutil.Process(pid), live_pids)
        except (OSError, ValueError, psutil.Error):
            continue  # Partial records, inaccessible processes and races all skip cleanup.
