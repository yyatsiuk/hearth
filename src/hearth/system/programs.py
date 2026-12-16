"""Where Windows installs programs."""

from collections.abc import Mapping
from pathlib import Path


def program_folders(environment: Mapping[str, str]) -> tuple[Path, ...]:
    """The Program Files folders, 64-bit first.

    An agent built on the Python MCP SDK passes a short list of variables on. It has the
    system drive and lacks PROGRAMFILES, so the usual places on that drive come last.
    """
    names = ("PROGRAMFILES", "PROGRAMW6432", "PROGRAMFILES(X86)")
    folders = [Path(environment[name]) for name in names if environment.get(name)]
    if drive := environment.get("SYSTEMDRIVE"):
        folders += [Path(f"{drive}/Program Files"), Path(f"{drive}/Program Files (x86)")]
    return tuple(dict.fromkeys(folders))
