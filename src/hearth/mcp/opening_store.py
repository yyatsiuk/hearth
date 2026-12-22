"""The stored answers to a session's opening requests, and when they may be used.

An answer is kept under its request and the configuration that produced it, beside the stamps
of what it was made from: the package's loaded modules, the packaged declarations, the
installed-packages folders and, in a git checkout, the log of its HEAD. A change to any of them,
by `git pull`, an edit or a reinstall, sets every answer aside. A check costs one stat a file
and lists no folder. This runs before the server is imported, so it imports the standard library
only. A missing or broken store only costs speed.
"""

import hashlib
import json
import os
import stat
import sys
import time
from collections.abc import Sequence

_NAME = "mcp-opening.json"
_STORE_BYTES = 4_000_000
_SETTINGS_BYTES = 1_000_000
_KEPT = 32  # five or six requests a client: room for several clients and tool sets
_PACKAGE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # noqa: PTH100, PTH120


def _debug(message: str, error: Exception) -> None:
    import logging  # noqa: PLC0415 - only a failure pays for it

    logging.getLogger(__name__).debug(message, error)


def _stamp(path: str) -> list[int] | None:
    try:
        info = os.stat(path)  # noqa: PTH116
    except OSError:
        return None
    return [info.st_mtime_ns, info.st_ctime_ns, info.st_size, info.st_ino]


def _content(path: str) -> str:
    """What a settings file holds, or what stands in its place."""
    try:
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode) or info.st_size > _SETTINGS_BYTES:
            return f"{info.st_mode} {info.st_size} {info.st_mtime_ns}"
        with open(path, "rb") as stream:  # noqa: PTH123
            return hashlib.sha256(stream.read()).hexdigest()
    except OSError as error:
        return f"errno {error.errno}"


def _configuration(arguments: Sequence[str], home: str) -> str:
    """Everything outside the package that an opening answer depends on, as one digest."""
    policy = os.environ.get("HEARTH_POLICY_FILE", "~/.config/hearth/policy.toml")
    # Settings reads its variables whatever their case.
    variables = sorted(
        item for item in os.environ.items() if item[0].upper().startswith(("HEARTH_", "_HEARTH_"))
    )
    parts = [
        list(arguments),
        variables,
        [sys.executable, sys.version, sys.flags.optimize, _PACKAGE],  # -OO drops docstrings
        _content(os.path.join(home, "config.toml")),  # noqa: PTH118
        _content(os.path.abspath(os.path.expanduser(policy))),  # noqa: PTH100, PTH111
    ]
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


def _checkout_log() -> set[str]:
    """The HEAD log of the git checkout hearth runs from, if it does. A pull or a checkout
    writes there, also one that changes nothing the answers are made from."""
    git = os.path.join(os.path.dirname(os.path.dirname(_PACKAGE)), ".git")  # noqa: PTH118, PTH120
    try:
        if os.path.isfile(git):  # noqa: PTH113 - a linked worktree names its own folder
            with open(git, encoding="utf-8") as stream:  # noqa: PTH123
                named = stream.read().partition("gitdir:")[2].strip()
            git = os.path.join(os.path.dirname(git), named)  # noqa: PTH118, PTH120
    except (OSError, ValueError) as error:
        _debug("Could not read the checkout's .git file: %s", error)
        return set()
    log = os.path.join(git, "logs", "HEAD")  # noqa: PTH118
    return {log} if os.path.isfile(log) else set()  # noqa: PTH113


def _sources() -> set[str]:
    """What this process's answers came from."""
    files = {
        path
        for module in list(sys.modules.values())
        if (path := getattr(module, "__dict__", {}).get("__file__"))
        and path.startswith(_PACKAGE + os.sep)
    }
    installed = {path for path in sys.path if path.endswith("-packages")}
    declarations = os.path.join(_PACKAGE, "mcp", "catalog.json")  # noqa: PTH118
    return files | installed | _checkout_log() | {declarations}


def _read(path: str) -> tuple[dict[str, list[int]], dict[str, str]]:
    """The stored files and answers, or nothing once any of the files has changed."""
    try:
        info = os.stat(path)  # noqa: PTH116
        if not stat.S_ISREG(info.st_mode) or info.st_size > _STORE_BYTES:
            return {}, {}  # a pipe at the path would block the open
        with open(path, "rb") as stream:  # noqa: PTH123
            stored = json.loads(stream.read())
        files, answers = dict(stored["files"]), dict(stored["answers"])
        if not files or any(_stamp(name) != stamp for name, stamp in files.items()):
            return {}, {}
        if not all(isinstance(line, str) for line in answers.values()):
            return {}, {}
    except FileNotFoundError:
        return {}, {}
    except (OSError, ValueError, TypeError, KeyError, RecursionError) as error:
        _debug("Ignoring the stored MCP opening: %s", error)
        return {}, {}
    return files, answers


def _write(path: str, data: bytes) -> None:
    """Replace the store in one step with a file only its owner can read."""
    import tempfile  # noqa: PLC0415 - only a session that writes pays for these
    from pathlib import Path  # noqa: PLC0415

    from hearth.config.private_files import private_directory  # noqa: PLC0415
    from hearth.system.files import replace  # noqa: PLC0415

    folder = private_directory(Path(path).parent)
    descriptor, temporary = tempfile.mkstemp(dir=folder, prefix=".mcp-opening-")
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
        replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


class OpeningStore:
    """One session's view of the store. Make it before the server's modules are imported."""

    def __init__(self, arguments: Sequence[str]) -> None:
        self._started = time.time_ns()
        self._arguments = tuple(arguments)
        home = os.environ.get("HEARTH_HOME", "~/.hearth")
        self._home = os.path.abspath(os.path.expanduser(home))  # noqa: PTH100, PTH111
        self._path = os.path.join(self._home, _NAME)  # noqa: PTH118
        self._configuration = _configuration(self._arguments, self._home)
        self._answers = _read(self._path)[1]
        self._changes: dict[str, str | None] = {}

    def key(self, *request: str) -> str:
        return hashlib.sha256("\n".join((self._configuration, *request)).encode()).hexdigest()

    def get(self, key: str) -> bytes | None:
        line = self._answers.get(key)
        return None if line is None else line.encode()

    def put(self, key: str, line: bytes | None) -> None:
        """Keep an answer, or with None forget the one held."""
        text = None if line is None else line.decode()
        if self._answers.get(key) != text:
            self._changes[key] = text

    def save(self) -> None:
        """Write what changed, unless what this process read may have changed under it."""
        if not self._changes:
            return
        changes, self._changes = self._changes, {}
        if _configuration(self._arguments, self._home) != self._configuration:
            return
        stamps: dict[str, list[int]] = {}
        for name in _sources():
            stamp = _stamp(name)
            # Modified or put in place since this process began: it may hold the older code.
            if stamp is None or max(stamp[0], stamp[1]) >= self._started:
                return
            stamps[name] = stamp
        files, answers = _read(self._path)  # other sessions' answers, while their files hold
        kept = {key: line for key, line in answers.items() if key not in changes}
        kept.update((key, line) for key, line in changes.items() if line is not None)
        newest = dict(list(kept.items())[-_KEPT:])
        try:
            _write(self._path, json.dumps({"files": files | stamps, "answers": newest}).encode())
        except OSError as error:
            _debug("Could not store the MCP opening: %s", error)

    def discard(self) -> None:
        """Forget every answer."""
        try:
            os.unlink(self._path)  # noqa: PTH108
        except OSError as error:
            _debug("Could not remove the stored MCP opening: %s", error)
