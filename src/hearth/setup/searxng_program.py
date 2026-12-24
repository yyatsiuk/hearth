"""The SearXNG that hearth runs itself: its pinned version, its place and whether it is there.

SearXNG (AGPL-3.0) stays a separate, unmodified program that hearth reaches over HTTP. Setup
downloads it; no part of it is in this repository or in hearth's wheel.
"""

import hashlib
import os
import sys
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import Literal

from hearth.config import SearchSettings

# The commit of the image in data/compose.yaml, so both ways of running search answer alike.
COMMIT = "a7128d5d1d5af2837a68fbeaaee9c3e8391aa9cf"
VERSION = "2026.11.14+a7128d5d1"
ARCHIVE_URL = f"https://github.com/searxng/searxng/archive/{COMMIT}.tar.gz"
# Of the uncompressed archive: GitHub packs it on request, and has changed its gzip before.
# Check with: curl -L ARCHIVE_URL | gunzip | shasum -a 256
ARCHIVE_SHA256 = "f699a4e3ac5524be59a5de05dd068f574aeb6570453b7c51bb3359b69ac410a6"

# What `search.searxng_url` is when nobody set it.
DEFAULT_URL = "http://127.0.0.1:8081"

State = Literal["missing", "outdated", "current"]


@dataclass(frozen=True)
class Program:
    """The folders under one hearth home. `folder` appears only when it is complete."""

    home: Path

    @property
    def folder(self) -> Path:
        return self.home / "search/program"

    @property
    def data(self) -> Path:
        """Holds one new folder for each start, the only place the program can write to."""
        return self.home / "search/program-data"

    @property
    def control(self) -> Path:
        """What hearth writes for it and reads back, out of the program's reach.

        Setup makes this folder when it chooses the program for a home. From then on search
        never goes back to whatever answers at the default address.
        """
        return self.home / "search/program-control"

    @property
    def chosen(self) -> bool:
        return self.control.is_dir()

    def state(self) -> State:
        # The interpreter is a link to the Python it was made with, which can be removed.
        if not python_in(self.folder).is_file() or not (self.folder / "pin").is_file():
            return "missing"
        installed = (self.folder / "pin").read_text(encoding="utf-8").strip()
        return "current" if installed == pin() else "outdated"


def python_in(folder: Path) -> Path:
    return folder / "venv/bin/python"


def requirements() -> bytes:
    return files("hearth.setup").joinpath("data", "searxng", "requirements.txt").read_bytes()


def pin() -> str:
    """Changes with the commit or any dependency; the settings are written at every start."""
    return hashlib.sha256(f"{COMMIT} {ARCHIVE_SHA256}\n".encode() + requirements()).hexdigest()


def supported() -> bool:
    """SearXNG imports `pwd` (searx/valkeydb.py), which Windows does not have."""
    return sys.platform != "win32"


def uses_docker(home: Path) -> bool:
    """Setup made a container for this home, or is asked for one by its port."""
    return (home / "search/.env").exists() or os.getenv("HEARTH_SEARXNG_PORT") is not None


def runs_program(home: Path, search: SearchSettings) -> bool:
    """Search belongs to hearth's own program: no container and no address the person chose."""
    return supported() and not uses_docker(home) and "searxng_url" not in search.model_fields_set
