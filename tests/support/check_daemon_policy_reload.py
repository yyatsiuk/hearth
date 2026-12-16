"""Check policy changes across the daemon boundary.

Run with `uv run python -m tests.support.check_daemon_policy_reload`.
"""

import json
import logging
import os
import tempfile
from pathlib import Path

import httpx

from hearth.config.daemon_paths import paths as daemon_paths
from tests.support.check_product import command
from tests.support.local_product import LocalProductHandler, local_product_server

logger = logging.getLogger(__name__)


def policy_handoff(home: Path, env: dict[str, str], url: str, http: httpx.Client) -> None:
    first = command(home, env, "allowed", "scrape", url, "--fresh", "--json")
    assert first.returncode == 0, first.stdout + first.stderr
    old = http.get("/v1/health").json()
    hits = len(LocalProductHandler.hits)
    denied_env = {**env, "HEARTH_POLICY": '[{"host":"::1","deny":true}]'}
    denied = command(home, denied_env, "denied", "scrape", url, "--fresh", "--json")
    assert denied.returncode == 1 and json.loads(denied.stdout)["status"] == "error"
    current = http.get("/v1/health").json()
    assert current["pid"] != old["pid"] and current["policy_hash"] != old["policy_hash"]
    assert len(LocalProductHandler.hits) == hits
    # Whitespace/key order and canonical IPv6 spelling cannot change the effective hash.
    canonical = {**env, "HEARTH_POLICY": '[ { "deny": true, "host": "0:0:0:0:0:0:0:1" } ]'}
    started = command(home, canonical, "canonical", "daemon", "start")
    assert started.returncode == 0, started.stdout + started.stderr
    same = http.get("/v1/health").json()
    assert same["pid"] == current["pid"] and same["policy_hash"] == current["policy_hash"]
    assert len(LocalProductHandler.hits) == hits
    logger.info("PASS environment deny: daemon replaced, no fetch; canonical policy reuses daemon")


def hot_reload(home: Path, env: dict[str, str], url: str, http: httpx.Client) -> None:
    started = command(home, env, "reset", "daemon", "start")
    assert started.returncode == 0, started.stdout + started.stderr
    policy = Path(env["HEARTH_POLICY_FILE"])
    body = {"cwd": str(home), "url": url, "options": {"fresh": True}}
    hits = len(LocalProductHandler.hits)
    for kind in ("fifo", "symlink_loop", "oversized"):
        policy.unlink()
        if kind == "fifo":
            os.mkfifo(policy)
        elif kind == "symlink_loop":
            policy.symlink_to(policy)
        else:
            policy.write_bytes(b"#" + b" " * (64 * 1024))
        assert http.get("/v1/health").json()["policy_error"]
        denied = http.post("/v1/scrape", json=body)
        assert denied.status_code == 200 and denied.json()["status"] == "error", denied.text
        assert len(LocalProductHandler.hits) == hits
        logger.info("PASS hot %s: health responsive, admission refused, no fetch", kind)
    policy.write_text("", encoding="utf-8")
    assert http.get("/v1/health").json()["policy_error"] is None
    assert http.post("/v1/scrape", json=body).json()["status"] == "ok"
    assert len(LocalProductHandler.hits) == hits + 1
    policy.write_text("[broken", encoding="utf-8")
    doctor = command(home, env, "broken-doctor", "doctor")
    assert doctor.returncode == 2 and len(doctor.stderr.splitlines()) == 1, doctor.stderr
    assert str(policy) in doctor.stderr and "Fix" in doctor.stderr
    assert len(LocalProductHandler.hits) == hits + 1
    logger.info("PASS repair restores admission; broken doctor exits 2 with one actionable line")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    home = Path(tempfile.mkdtemp(prefix="hearth-r2-", dir="/tmp"))
    (home / "checks").mkdir()
    policy = home / "policy.toml"
    policy.write_text("", encoding="utf-8")
    env = {key: value for key, value in os.environ.items() if not key.startswith("HEARTH_")}
    env.update(
        HEARTH_HOME=str(home),
        HEARTH_POLICY_FILE=str(policy),
        HEARTH_POLICY_DEFAULTS__ALLOW_PRIVATE_HOSTS="true",
        HEARTH_POLICY_DEFAULTS__DEFAULT_MIN_INTERVAL_S="0",
        HEARTH_POLICY_DEFAULTS__DEFAULT_JITTER_S="0",
    )
    logger.info("HEARTH_HOME=%s", home)
    socket_path = daemon_paths().model_copy(update={"home": home}).socket
    try:
        with (
            local_product_server() as base,
            httpx.Client(
                transport=httpx.HTTPTransport(uds=str(socket_path)),
                base_url="http://hearth",
                timeout=2,
                trust_env=False,
            ) as http,
        ):
            policy_handoff(home, env, base + "/notes.txt", http)
            hot_reload(home, env, base + "/notes.txt", http)
    finally:
        policy.unlink(missing_ok=True)
        policy.write_text("", encoding="utf-8")
        stopped = command(home, env, "stop", "daemon", "stop")
        assert stopped.returncode == 0, stopped.stdout + stopped.stderr
        assert not socket_path.exists()
        logger.info("PASS cleanup; artifacts: %s", home / "checks")


if __name__ == "__main__":
    main()
