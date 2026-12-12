"""Private run directories and subscription-only login for isolated clients."""

import fcntl
import hashlib
import json
import logging
import math
import os
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from evals.capability.invalid import InvalidRun
from evals.capability.login import codex_login, login_state

OWNER = Path.home()
REPO = Path(__file__).resolve().parents[2]
CLAUDE = OWNER / ".local/bin/claude"
# The benchmark pins Codex CLI 0.170.0 (pin.py). The owner's ~/.local/bin/codex follows the
# updater: on 2026-12-12 it moved to 0.177.3, whose rollout trace stores payload references as
# {kind, raw_payload_id, shard} in zstd shards instead of {path}, and every Codex arm failed with
# KeyError 'path' in steps.trace_payload. Run the pinned release directly.
CODEX_RELEASE = "0.170.0-aarch64-apple-darwin"
CODEX = OWNER / ".codex/packages/standalone/releases" / CODEX_RELEASE / "bin/codex"
BENCH = OWNER / ".hearth-bench"
OPUS = "claude-opus-5-5"
SONNET = "claude-sonnet-5-5"
REFRESH_WINDOW = 15 * 60
logger = logging.getLogger(__name__)


def external(path: Path) -> Path:
    target = path.expanduser().resolve()
    if not target.is_relative_to(BENCH.resolve()) or target == BENCH.resolve():
        raise ValueError("choose a new run directory below ~/.hearth-bench")
    if target.is_relative_to(REPO) or target.is_relative_to(OWNER / ".hearth"):
        raise ValueError("benchmark state needs a separate home")
    return target


def machine_policy() -> Path | None:
    override = os.environ.get("HEARTH_POLICY_FILE")
    path = (
        Path(override).expanduser().resolve() if override else OWNER / ".config/hearth/policy.toml"
    )
    if not path.is_file():
        if override:
            raise ValueError("required machine policy is missing")
        return None
    return path


def policy_hash() -> str | None:
    path = machine_policy()
    return hashlib.sha256(path.read_bytes()).hexdigest() if path is not None else None


def _read_keychain() -> bytes | None:
    result = subprocess.run(
        ["/usr/bin/security", "find-generic-password", "-s", "Claude Code-credentials", "-w"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    return result.stdout if result.returncode == 0 else None


@dataclass(frozen=True)
class _Login:
    token: str = field(repr=False)
    expires_at: float


def _login(read_keychain: Callable[[], bytes | None]) -> _Login | None:
    try:
        raw = read_keychain()
        if raw is None:
            return None
        oauth = json.loads(raw)["claudeAiOauth"]
        token = oauth["accessToken"]
        if not isinstance(token, str) or not token:
            return None
        expiry = oauth.get("expiresAt")
        if expiry is None:
            return _Login(token, math.inf)
        expires_at = float(expiry) / 1000
        return _Login(token, expires_at) if math.isfinite(expires_at) else None
    except (KeyError, OSError, ValueError, TypeError, OverflowError):
        # Keychain and parse errors can contain credential data.
        return None


def _refresh(run: Callable[..., subprocess.CompletedProcess[bytes]]) -> bool:
    # Use the owner's login, without inheriting API keys or provider overrides. Claude Code
    # finds its keychain login by user name: without USER it reports "Not logged in".
    owner = ("HOME", "USER", "LOGNAME", "PATH", "LANG", "TMPDIR")
    env = {key: os.environ[key] for key in owner if key in os.environ}
    try:
        with tempfile.TemporaryDirectory(prefix="claude-login-") as cwd:
            result = run(
                [str(CLAUDE), "-p", "Reply with the single word OK."],
                cwd=cwd,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=120,
                check=False,
            )
            return result.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def subscription(
    *,
    read_keychain: Callable[[], bytes | None] = _read_keychain,
    clock: Callable[[], float] = time.time,
    run: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
) -> str:
    if (token := os.getenv("CLAUDE_CODE_OAUTH_TOKEN")) is not None:
        if token:
            return token
        raise InvalidRun("login", "Claude subscription login missing")

    login = _login(read_keychain)
    if login is None:
        raise InvalidRun("login", "Claude subscription login missing")
    if login.expires_at > clock() + REFRESH_WINDOW:
        return login.token

    lock_path = login_state(OWNER) / "claude.lock"
    with os.fdopen(os.open(lock_path, os.O_WRONLY | os.O_CREAT, 0o600), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        login = _login(read_keychain)
        if login is not None and login.expires_at > clock() + REFRESH_WINDOW:
            return login.token
        refreshed = _refresh(run)
        login = _login(read_keychain)
        if refreshed and login is not None and login.expires_at > clock():
            logger.info("Claude subscription login refresh succeeded")
            return login.token
        logger.info("Claude subscription login refresh failed")
    raise InvalidRun("login", "Claude subscription login expired")


@dataclass(frozen=True)
class Session:
    root: Path
    cwd: Path
    home: Path
    env: dict[str, str]


@contextmanager
def session(vendor: str) -> Iterator[Session]:
    with tempfile.TemporaryDirectory(prefix="reader-run-") as tmp, ExitStack() as stack:
        root = Path(tmp).resolve()
        cwd = root / "work"
        home = root / "home"
        cwd.mkdir()
        home.mkdir()
        env = {
            "HOME": str(home),
            "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
            "LANG": "en_US.UTF-8",
            "TMPDIR": str(root / "tmp"),
        }
        (root / "tmp").mkdir()
        if vendor == "gpt":
            config = home / ".codex"
            stack.enter_context(codex_login(OWNER, config))
            env["CODEX_HOME"] = str(config)
        elif vendor == "claude":
            env.update(
                CLAUDE_CONFIG_DIR=str(cwd / ".session"),
                CLAUDE_CODE_OAUTH_TOKEN=subscription(),
                DISABLE_AUTOUPDATER="1",
            )
        elif vendor == "grok":
            (home / "Library").mkdir()
            (home / "Library" / "Keychains").symlink_to(OWNER / "Library" / "Keychains")
            cursor = home / ".cursor"
            cursor.mkdir()
            settings = OWNER / ".cursor" / "cli-config.json"
            if settings.is_file():
                shutil.copyfile(settings, cursor / "cli-config.json")
            env.update(CURSOR_CLI_COMPAT="1", PATH="/usr/bin:/bin:/usr/sbin:/sbin", TERM="dumb")
        elif vendor != "docker":
            raise ValueError("unknown client")
        yield Session(root, cwd, home, env)
