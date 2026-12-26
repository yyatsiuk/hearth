"""`uvx hearth-reader setup`: install hearth for good first, then set it up from there.

uvx runs a package from uv's cache, which uv may empty at any time. An agent's configuration needs
a program that stays, so setup continues in the one that `uv tool install` puts in place.
"""

import os
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

PACKAGE = "hearth-reader"


def runs_from_cache() -> bool:
    """Whether uvx started this program from uv's cache."""
    # uv marks its cache folder with this file, and names itself to the programs it starts.
    # A virtual environment holds the file too, so only the folders above it count.
    return "UV" in os.environ and any(
        (folder / "CACHEDIR.TAG").is_file() for folder in Path(sys.prefix).parents
    )


def _uv(*args: str, output: int | None = None) -> "subprocess.CompletedProcess[str]":
    return subprocess.run(  # noqa: S603 - the uv that started this program
        [os.environ["UV"], *args], stdout=output, text=True, encoding="utf-8", check=False
    )


def install_and_continue(arguments: Sequence[str], emit: Callable[[str], None]) -> int:
    """Install the package as a uv tool and run its own `hearth setup`."""
    emit("Installing hearth...")
    if _uv("tool", "install", "--quiet", "--upgrade", PACKAGE).returncode:
        raise ValueError(f"uv could not install it. Run uv tool install {PACKAGE} to see why.")
    folder = _uv("tool", "dir", "--bin", output=subprocess.PIPE).stdout.strip()
    program = Path(folder) / ("hearth.exe" if sys.platform == "win32" else "hearth")
    if not folder or not program.is_file():
        raise ValueError("uv installed hearth in an unknown place. Run hearth setup.")
    code = subprocess.run([str(program), "setup", *arguments], check=False).returncode  # noqa: S603
    if folder not in os.environ.get("PATH", "").split(os.pathsep):
        emit("To use the hearth command here, run uv tool update-shell and open a new terminal.")
    return code
