"""Private run directories and subscription-only login for isolated clients."""

import hashlib
import json
import os
import subprocess
import tempfile
import time
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path

from evals.capability.invalid import InvalidRun
from evals.capability.login import codex_login

OWNER = Path.home()
REPO = Path(__file__).resolve().parents[2]
CLAUDE = OWNER / ".local/bin/claude"
CODEX = OWNER / ".local/bin/codex"
BENCH = OWNER / ".hearth-bench"
OPUS = "claude-opus-5-5"
SONNET = "claude-sonnet-5-5"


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


def subscription() -> str:
    if token := os.getenv("CLAUDE_CODE_OAUTH_TOKEN"):
        return token
    # Read the subscription login in memory. Never pass it in argv or a Docker image layer.
    keychain = subprocess.run(
        ["/usr/bin/security", "find-generic-password", "-s", "Claude Code-credentials", "-w"],
        capture_output=True,
        check=False,
    )
    if keychain.returncode == 0:
        oauth = json.loads(keychain.stdout)["claudeAiOauth"]
        if oauth.get("expiresAt") and float(oauth["expiresAt"]) / 1000 <= time.time():
            raise InvalidRun("login", "Claude subscription login expired")
        if token := oauth.get("accessToken"):
            return str(token)
    raise InvalidRun("login", "Claude subscription login missing")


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
            auth = OWNER / ".codex/auth.json"
            stack.enter_context(codex_login(auth, BENCH, config))
            env["CODEX_HOME"] = str(config)
        elif vendor == "claude":
            env.update(
                CLAUDE_CONFIG_DIR=str(cwd / ".session"),
                CLAUDE_CODE_OAUTH_TOKEN=subscription(),
                DISABLE_AUTOUPDATER="1",
            )
        elif vendor != "docker":
            raise ValueError("unknown client")
        yield Session(root, cwd, home, env)
