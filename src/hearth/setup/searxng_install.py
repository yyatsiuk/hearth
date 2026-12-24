"""Download the pinned SearXNG, build its environment, and put both in place in one step."""

import hashlib
import logging
import shutil
import subprocess
import sys
import tarfile
import zlib
from collections.abc import Callable
from pathlib import Path

import httpx

from hearth.setup.searxng_program import (
    ARCHIVE_SHA256,
    ARCHIVE_URL,
    COMMIT,
    VERSION,
    Program,
    pin,
    python_in,
    requirements,
)
from hearth.system.files import private_mode, remove_tree

logger = logging.getLogger(__name__)
_ATTEMPTS = 3
_MAX_ARCHIVE = 100 * 1024 * 1024  # it unpacks to 23 MB
_BUILD_S = 600
# SearXNG otherwise asks git for its version, and fails to start where git is missing. This is
# the file its own packaging writes for a copy outside a repository (searx/version.py).
_VERSION_FILE = f"""\
VERSION_STRING = "{VERSION}"
VERSION_TAG = "{VERSION}"
DOCKER_TAG = "{VERSION.replace("+", "-")}"
GIT_URL = "https://github.com/searxng/searxng"
GIT_BRANCH = "master"
"""


def install(program: Program, replace: Callable[[], None]) -> None:
    """Build beside the installed program; `replace` ends its use just before the swap.

    A failure before the swap leaves what was there. What a broken run left is removed first.
    """
    new, old = (program.folder.with_name(f"program.{part}") for part in ("new", "old"))
    for leftover in (new, old):
        if leftover.exists():
            remove_tree(leftover)
    new.mkdir(mode=private_mode(new), parents=True)
    try:
        archive = new / "searxng.tar"
        _download(archive)
        _unpack(archive, new / "src")
        archive.unlink()
        _environment(new)
        (new / "pin").write_text(pin() + "\n", encoding="utf-8")
        replace()
        if program.folder.exists():
            program.folder.rename(old)
        new.rename(program.folder)
    finally:
        for leftover in (new, old):
            if leftover.exists():
                remove_tree(leftover)


def _download(target: Path) -> None:
    for attempt in range(1, _ATTEMPTS + 1):
        try:
            found = _fetch(target)
            break
        except (httpx.HTTPError, zlib.error) as exc:
            logger.warning("SearXNG download %d failed: %s", attempt, type(exc).__name__)
            if attempt == _ATTEMPTS:
                raise ValueError(
                    f"Could not download SearXNG from github.com ({type(exc).__name__}). "
                    "Check the connection, then run hearth setup again."
                ) from exc
    if found != ARCHIVE_SHA256:
        raise ValueError(
            "The SearXNG archive from github.com is not the one this hearth version expects. "
            "Nothing of it was installed. Update hearth, then run hearth setup again."
        )


def _fetch(target: Path) -> str:
    """Write the uncompressed archive and return its SHA-256. GitHub serves no partial
    downloads of it, so a broken one starts again."""
    digest, unzip, size = hashlib.sha256(), zlib.decompressobj(wbits=31), 0
    with (
        target.open("wb") as output,
        httpx.stream("GET", ARCHIVE_URL, follow_redirects=True, timeout=30) as response,
    ):
        response.raise_for_status()
        for packed in response.iter_raw(64 * 1024):
            chunk = unzip.decompress(packed, _MAX_ARCHIVE)
            size += len(chunk)
            if size > _MAX_ARCHIVE or unzip.unconsumed_tail:
                raise ValueError("The SearXNG archive is larger than expected.")
            digest.update(chunk)
            output.write(chunk)
    if not unzip.eof:
        raise httpx.RemoteProtocolError("The archive ended early")
    return digest.hexdigest()


def _unpack(archive: Path, target: Path) -> None:
    """The program and its licence; its documentation, tests and web sources stay out."""
    root = f"searxng-{COMMIT}/"
    with tarfile.open(archive, "r:") as tar:
        for member in tar:
            name = member.name.removeprefix(root)
            if name == "LICENSE" or name.startswith("searx/"):
                tar.extract(member.replace(name=name), target, filter="data")
    (target / "searx/version_frozen.py").write_text(_VERSION_FILE, encoding="utf-8")


def _environment(folder: Path) -> None:
    """Its own packages, apart from hearth's. Every file must match a pinned hash, and nothing
    is built from source, so no package code runs here."""
    wanted = folder / "requirements.txt"
    wanted.write_bytes(requirements())
    python = str(python_in(folder))
    checked = ["--quiet", "--require-hashes", "--only-binary", ":all:", "-r", str(wanted)]
    if uv := shutil.which("uv"):
        venv = [uv, "venv", "--quiet", "--no-project", "--python", sys.executable]
        packages = [uv, "pip", "install", "--compile-bytecode", "--python", python, *checked]
    else:
        venv = [sys.executable, "-m", "venv"]
        packages = [python, "-m", "pip", "install", "--disable-pip-version-check", *checked]
    _run([*venv, str(folder / "venv")], folder, "Could not create a Python environment")
    _run(packages, folder, "Could not install SearXNG's packages")
    # The program runs without the right to write its bytecode, and would compile at each start.
    source = str(folder / "src")
    _run([python, "-I", "-m", "compileall", "-q", source], folder, "Could not prepare SearXNG")


def _run(command: list[str], folder: Path, problem: str) -> None:
    try:
        subprocess.run(  # noqa: S603
            command,
            cwd=folder,
            check=True,
            timeout=_BUILD_S,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except subprocess.CalledProcessError as exc:
        lines = [line.strip() for line in (exc.stderr or exc.stdout).splitlines() if line.strip()]
        raise ValueError(f"{problem}: {' '.join(lines[-4:])[-600:]}") from exc
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(f"{problem} ({type(exc).__name__}). Run hearth setup again.") from exc
