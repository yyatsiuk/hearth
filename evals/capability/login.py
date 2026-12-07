"""Carry subscription refreshes between clean Codex homes without copying user configuration."""

import fcntl
import hashlib
import json
import os
import shutil
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from evals.capability.invalid import InvalidRun

LOGIN_FOLDER = ".capbench-login"


def subscription_bytes(path: Path) -> bytes:
    try:
        raw = path.read_bytes()
        data = json.loads(raw)
        if data.get("auth_mode") == "chatgpt" and data.get("tokens", {}).get("refresh_token"):
            return raw
    except (OSError, ValueError, AttributeError):
        pass
    raise InvalidRun("login", "ChatGPT subscription login missing or invalid")


def private_write(path: Path, data: bytes) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as scratch:
        scratch.write(data)
        scratch.flush()
        os.fsync(scratch.fileno())
    Path(scratch.name).replace(path)


def login_state(owner_home: Path) -> Path:
    # Codex advertises skill roots under this resolved path in its developer context.
    state = owner_home / LOGIN_FOLDER
    state.mkdir(mode=0o700, exist_ok=True)
    state.chmod(0o700)
    return state


@contextmanager
def codex_login(owner_home: Path, isolated: Path) -> Iterator[None]:
    # Only auth.json crosses a session boundary. Keep the CLI's writable copy on disk so
    # an atomic token refresh survives even SIGKILL, which skips Python's finally blocks.
    state = login_state(owner_home)
    live = state / "active"
    saved = state / "auth.json"
    source = state / "source"
    with (state / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        original = subscription_bytes(owner_home / ".codex/auth.json")
        fingerprint = hashlib.sha256(original).digest()
        if source.is_file() and source.read_bytes() == fingerprint:
            if (live / "auth.json").is_file():
                private_write(saved, subscription_bytes(live / "auth.json"))
        else:
            private_write(saved, original)
        if live.exists():
            shutil.rmtree(live)
        private_write(source, fingerprint)
        live.mkdir(mode=0o700)
        private_write(live / "auth.json", subscription_bytes(saved))
        # The client sees only its temporary HOME and CODEX_HOME.
        isolated.symlink_to(live, target_is_directory=True)
        try:
            yield
        finally:
            private_write(saved, subscription_bytes(live / "auth.json"))
            isolated.unlink()
            shutil.rmtree(live)
