"""Run Python children in Hearth's home, preserving caller-relative configuration paths."""

import os
from pathlib import Path
from typing import TypedDict

from hearth.config import hearth_home
from hearth.config.private_files import private_directory


class ChildContext(TypedDict):
    cwd: Path
    env: dict[str, str]


def child_context() -> ChildContext:
    home = private_directory(hearth_home())
    env = dict(os.environ, HEARTH_HOME=str(home))
    for key in ("HEARTH_POLICY_FILE", "HEARTH_EVALS_DIR"):
        if key in env:
            env[key] = str(Path(env[key]).expanduser().absolute())
    return {"cwd": home, "env": env}
