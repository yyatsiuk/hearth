"""One line a person can paste into the terminal of this system."""

import re
import shlex
import sys
from collections.abc import Sequence

# What PowerShell reads as one plain word; anything else is quoted.
_PLAIN = re.compile(r"[A-Za-z0-9_\-.:\\/=+]+")
_ACTIVE = re.compile(r"([`\"$])")


def _powershell_word(argument: str) -> str:
    # A bare `--` never reaches a PowerShell script, such as the claude.ps1 that npm installs.
    if _PLAIN.fullmatch(argument) and argument != "--":
        return argument
    # Inside double quotes PowerShell still expands `$` and reads a backtick as its escape.
    return '"' + _ACTIVE.sub(r"`\1", argument) + '"'


def command_line(args: Sequence[str]) -> str:
    """`args` as one command line: `shlex.join` on POSIX, PowerShell words on Windows."""
    if sys.platform != "win32":
        return shlex.join(args)
    line = " ".join(_powershell_word(argument) for argument in args)
    # PowerShell runs a quoted program only through the call operator.
    return f"& {line}" if line.startswith('"') else line
