"""Starting hearth's own child processes, without windows and with their real process ID."""

import subprocess
import sys

# A console program started by a process without a console opens a window of its own.
if sys.platform == "win32":
    NO_WINDOW = subprocess.CREATE_NO_WINDOW
else:
    NO_WINDOW = 0


def python_executable() -> str:
    """The interpreter to start hearth's own workers with.

    In a Windows virtual environment `python.exe` is a launcher that starts the real
    interpreter as a second process. The process ID, the memory use and the exit code of
    what we started would then be the launcher's. Like `multiprocessing`, start the real
    one, and name the environment in `python_environment`.
    """
    if sys.platform == "win32":
        base: str = getattr(sys, "_base_executable", sys.executable)
        return base
    return sys.executable


def python_environment() -> dict[str, str]:
    """Variables for a child that `python_executable` starts."""
    if sys.platform != "win32":
        return {}
    # Text in pipes, logs and tracebacks is otherwise in the ANSI code page.
    environment = {"PYTHONUTF8": "1"}
    if python_executable() != sys.executable:
        environment["__PYVENV_LAUNCHER__"] = sys.executable  # use this virtual environment
    return environment
