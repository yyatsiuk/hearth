"""Locate hearth processes by their executable, arguments and private data directory."""

import json
import os
import re
import subprocess
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

import psutil

_BROWSER_NAMES = {
    "chrome",
    "chromium",
    "chromium-browser",
    "google chrome",
    "google chrome for testing",
    "google chrome beta",
    "google chrome dev",
    "google chrome canary",
    "headless_shell",
    "chrome-headless-shell",
}


@dataclass(frozen=True)
class OwnedProcess:
    process: psutil.Process  # Checks creation time before signalling a possibly reused PID.
    directory: Path
    kind: str
    custom_executable: Path | None = None

    def describe(self) -> str:
        return f"{self.kind} PID {self.process.pid} ({self.directory})"


def identify(process: psutil.Process, custom_executable: Path | None = None) -> OwnedProcess | None:
    args = process.cmdline()
    executable = Path(process.exe())
    name = executable.name.lower()
    if name.startswith("python") and args[1:-1] in (
        ["-m", "hearth.daemon", "--home"],  # Daemon started before safe-path launches.
        ["-P", "-m", "hearth.daemon", "--home"],
    ):
        home = Path(args[-1])
        if not home.is_absolute():
            home = Path(process.cwd()) / home
        return OwnedProcess(process, home.resolve(), "hearth daemon")
    if (name in _BROWSER_NAMES or executable == custom_executable) and not any(
        arg.startswith("--type=") for arg in args
    ):
        for arg in args[1:]:
            if arg.startswith("--user-data-dir="):
                profile = Path(arg.removeprefix("--user-data-dir="))
                if profile.is_absolute():
                    return OwnedProcess(process, profile.resolve(), "Chrome", custom_executable)
    return None


def find_processes(pattern: str, custom_executable: Path | None = None) -> list[OwnedProcess]:
    # Filter by UID and argument before opening any PID. Never read a process environment.
    result = subprocess.run(  # noqa: S603
        ["/usr/bin/pgrep", "-U", str(os.getuid()), "-f", "--", pattern],
        capture_output=True,
        timeout=5,
        check=False,
    )
    if result.returncode not in (0, 1):
        raise OSError(f"pgrep failed with status {result.returncode}")
    found = []
    for pid in result.stdout.split():
        try:
            process = psutil.Process(int(pid))
            if process.uids().real == os.getuid() and (
                match := identify(process, custom_executable)
            ):
                found.append(match)
        except psutil.NoSuchProcess:
            continue
    return found


def under_roots(
    roots: tuple[Path, ...], custom_executable: Path | None = None
) -> list[OwnedProcess]:
    # /tmp and /var are aliases of /private/tmp and /private/var on macOS.
    resolved = tuple(root.resolve() for root in roots)
    names = {str(root) for root in (*roots, *resolved)}
    names.update(
        str(root).removeprefix("/private") for root in resolved if str(root).startswith("/private/")
    )
    alternatives = "|".join(re.escape(name) for name in sorted(names))
    pattern = f"(--user-data-dir=|--home )({alternatives})(/|$)"
    return [
        item
        for item in find_processes(pattern, custom_executable)
        if any(item.directory.is_relative_to(root) for root in resolved)
    ]


def terminate(items: Iterable[OwnedProcess]) -> None:
    processes = []
    for item in items:
        try:
            if identify(item.process, item.custom_executable) == item:
                item.process.terminate()
                processes.append(item.process)
        except psutil.NoSuchProcess:
            continue
    _, waiting = psutil.wait_procs(processes, timeout=3)
    for process in waiting:
        try:
            process.kill()
        except psutil.NoSuchProcess:
            continue
    _, waiting = psutil.wait_procs(waiting, timeout=3)
    if waiting:
        raise RuntimeError(f"Could not stop process IDs {[p.pid for p in waiting]}")


def profile_owner(profile: Path) -> int | None:
    # Playwright places its profile under the daemon's marked private temporary directory.
    marker = profile / "hearth-owner.json"
    if profile.name.startswith("playwright_") and profile.parent.name.startswith("hearthd-"):
        marker = profile.parent / "hearth-owner.json"
    try:
        owner = json.loads(marker.read_text())["pid"]
        return owner if type(owner) is int and owner > 0 else None
    except (FileNotFoundError, NotADirectoryError, KeyError, TypeError, ValueError):
        return None


def owner_alive(pid: int, browser: psutil.Process) -> bool:
    try:
        owner = psutil.Process(pid)
        return (
            owner.create_time() <= browser.create_time() and owner.status() != psutil.STATUS_ZOMBIE
        )
    except psutil.NoSuchProcess:
        return False


def marked_daemon_homes(home: Path) -> tuple[Path, ...]:
    # A pre-lock foreground daemon may omit --home or use a symlinked path. Its
    # private profile directory still records the PID before it binds a listener.
    homes = []
    for marker in (home / "chrome").glob("hearthd-*/hearth-owner.json"):
        pid = profile_owner(marker.parent)
        if pid is None or pid == os.getpid():
            continue
        try:
            process = psutil.Process(pid)
            if (
                process.create_time() <= marker.stat().st_mtime
                and process.status() != psutil.STATUS_ZOMBIE
            ):
                args = process.cmdline()
                if "hearth.daemon" in args:
                    spelled = Path(args[-1]) if args[-2:-1] == ["--home"] else home
                    if not spelled.is_absolute():
                        spelled = Path(process.cwd()) / spelled
                    if spelled.resolve() == home.resolve():
                        homes.append(spelled)
        except (psutil.NoSuchProcess, FileNotFoundError):
            continue
    return tuple(homes)
