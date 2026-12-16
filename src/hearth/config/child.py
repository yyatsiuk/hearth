"""Run Python children in Hearth's home, preserving caller-relative configuration paths."""

import os
from pathlib import Path
from typing import TypedDict

from hearth.config.private_files import private_directory
from hearth.system.spawn import NO_WINDOW, python_environment

_LAUNCH_DIRECTORY = "_HEARTH_LAUNCH_DIRECTORY"


def hearth_home() -> Path:
    """Directory for all runtime state."""
    path = Path(os.environ.get("HEARTH_HOME", "~/.hearth")).expanduser()
    # Socket identity hashes this spelling. Collapse ".." without dereferencing symlinks.
    return Path(os.path.abspath(path))  # noqa: PTH100


def configured_path(path: Path) -> Path:
    """Keep configured paths relative to the original launch, across verifier and worker hops."""
    expanded = path.expanduser()
    if expanded.is_absolute():
        return expanded
    return Path(os.environ.get(_LAUNCH_DIRECTORY, ".")).absolute() / expanded


class ChildContext(TypedDict):
    cwd: Path
    env: dict[str, str]
    creationflags: int


def child_context() -> ChildContext:
    """How to start a Python child; its command begins with `python_executable()`."""
    home = private_directory(hearth_home())
    env = {**os.environ, **python_environment(), "HEARTH_HOME": str(home)}
    env[_LAUNCH_DIRECTORY] = str(configured_path(Path()))
    for key in ("HEARTH_POLICY_FILE", "HEARTH_EVALS_DIR"):
        if key in env:
            env[key] = str(Path(env[key]).expanduser().absolute())
    return {"cwd": home, "env": env, "creationflags": NO_WINDOW}
