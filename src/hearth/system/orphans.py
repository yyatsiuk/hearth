"""A background process that survives the process tree it was started from.

When a session ends, agents on Windows end an MCP server together with everything below it,
and the process tree is the chain of parent process IDs. The daemon serves every session, so
it must not be below the server that happened to start it. A short-lived helper starts it
and exits: the daemon's parent is then gone and no tree contains it.
"""

import subprocess
from pathlib import Path

import psutil

from hearth.system import orphan
from hearth.system.spawn import NO_WINDOW, python_environment, python_executable

_HELPER_S = 20


class Orphan:
    """The started process, with the part of Popen's interface that a launcher uses."""

    def __init__(self, pid: int) -> None:
        self.pid = pid
        try:
            self._process: psutil.Process | None = psutil.Process(pid)
        except psutil.NoSuchProcess:
            self._process = None  # It failed at once; its log says why.

    def poll(self) -> int | None:
        """None while it runs. Only a parent learns the exit code, so any other answer is 1."""
        try:
            if self._process is None or not self._process.is_running():
                return 1
            return 1 if self._process.status() == psutil.STATUS_ZOMBIE else None
        except psutil.NoSuchProcess:
            return 1

    def terminate(self) -> None:
        self._signal("terminate")

    def kill(self) -> None:
        self._signal("kill")

    def _signal(self, name: str) -> None:
        if self._process is not None:
            try:
                getattr(self._process, name)()
            except psutil.NoSuchProcess:
                self._process = None

    def wait(self, timeout: float | None = None) -> int:
        if self._process is not None:
            try:
                self._process.wait(timeout)
            except psutil.TimeoutExpired as exc:
                raise subprocess.TimeoutExpired("orphan", exc.seconds) from exc
        return 1


def spawn_orphan(command: list[str], *, cwd: Path, env: dict[str, str], log: Path) -> Orphan:
    """Start `command`, its output appended to `log`. Raises OSError when it cannot start."""
    launcher = python_environment().get("__PYVENV_LAUNCHER__", "")
    try:
        done = subprocess.run(  # noqa: S603 - this interpreter and a file of this package
            [python_executable(), "-I", "-S", orphan.__file__, str(log), launcher, *command],
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_HELPER_S,
            creationflags=NO_WINDOW,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise OSError(f"Could not start the background process in {_HELPER_S:g} s") from exc
    if done.returncode or not done.stdout.isdecimal():
        raise OSError(f"Could not start the background process: {done.stderr.strip()[-500:]}")
    return Orphan(int(done.stdout))
