"""Start the pinned Crawl4AI image on the run's shell network and stop it afterwards.

The mounted config is the image's own shipped file, unchanged (simulate_user stays on): the
owner decided on 2026-12-14 that rivals run at their shipped defaults. The API token is
generated per run.
"""

import difflib
import json
import re
import secrets
import subprocess
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from evals.capability.container_lease import LABEL, docker
from evals.capability.containers import PROXY
from evals.capability.invalid import InvalidRun

# Repository digest. The image ID sha256:50c6d7d2… does not resolve as a repository reference.
_DIGEST = "4603d7c4d69769673dfa1214fa9abbcac2a874d4d9af07d784782af528b65c68"
IMAGE = f"unclecode/crawl4ai@sha256:{_DIGEST}"
NAME = "capbench-crawl4ai"
CONFIG_READER = "capbench-crawl4ai-config"
CONFIG_PATH = "/app/config.yml"
PORT = 11235
_SSE_PATH = "/mcp/sse"
_READY_SECONDS = 30
_TRUE = re.compile(r"^([ \t]*)simulate_user:[ \t]*true[ \t]*$", re.M)


def without_simulate_user(text: str) -> tuple[str, str]:
    """Return the shipped config with its one simulate_user flag off, and the diff."""
    if len(_TRUE.findall(text)) != 1:
        raise ValueError("expected exactly one simulate_user: true in the shipped Crawl4AI config")
    patched = _TRUE.sub(r"\1simulate_user: false", text, count=1)
    diff = "".join(
        difflib.unified_diff(
            text.splitlines(keepends=True),
            patched.splitlines(keepends=True),
            fromfile="config.yml",
            tofile="config.yml",
        )
    )
    return patched, diff


def write_config(shipped: str, directory: Path) -> Path:
    """Mount the shipped config unchanged; the diff file records that nothing was changed."""
    if len(_TRUE.findall(shipped)) != 1:
        raise ValueError("expected exactly one simulate_user: true in the shipped Crawl4AI config")
    path = directory / "crawl4ai-config.yml"
    path.write_text(shipped)
    (directory / "crawl4ai-config.diff").write_text("")
    return path


def _lease(token: str) -> None:
    if not re.fullmatch(r"[a-f0-9]{32}", token):
        raise ValueError("expected a capbench lease token")


def _token(token: str) -> None:
    if not re.fullmatch(r"[a-f0-9]{32}", token):
        raise ValueError("expected a per-run Crawl4AI API token")


def shipped_argv(lease: str) -> tuple[str, ...]:
    """Read the image's own config without joining a network."""
    _lease(lease)
    script = f"print(open({CONFIG_PATH!r}).read(), end='')"
    return (
        "docker",
        "run",
        "--rm",
        "--name",
        f"{CONFIG_READER}-{lease}",
        "--label",
        f"{LABEL}={lease}",
        "--network",
        "none",
        "--entrypoint",
        "python3",
        IMAGE,
        "-c",
        script,
    )


def write_env_file(directory: Path, token: str) -> Path:
    """0600 env file. Docker reads it; the token is not a process argument."""
    _token(token)
    path = directory / "crawl4ai.env"
    path.write_text(f"CRAWL4AI_API_TOKEN={token}\n")
    path.chmod(0o600)
    return path


def write_mcp_config(directory: Path) -> Path:
    """MCP config whose header refers to the env var. The token is not in this file."""
    body = {
        "mcpServers": {
            "crawl4ai": {
                "type": "sse",
                "url": f"http://{NAME}:{PORT}{_SSE_PATH}",
                "headers": {"Authorization": "Bearer ${CRAWL4AI_API_TOKEN}"},
            }
        }
    }
    path = directory / "crawl4ai-mcp.json"
    path.write_text(json.dumps(body) + "\n")
    path.chmod(0o600)
    return path


def _private_file(path: Path, label: str) -> None:
    if not path.is_absolute() or path.stat().st_mode & 0o077:
        raise ValueError(f"{label} must be an absolute mode 0600 file")


def self_names(lease: str) -> tuple[str, ...]:
    """Names the sidecar calls itself by. They bypass the egress proxy.

    The MCP bridge serves every tool by POSTing to the sidecar's own REST API at
    127.0.0.1:11235 with httpx, which honours HTTP_PROXY. The egress proxy answers
    only GET, HEAD and CONNECT, so without this list every tool call got a 501.
    crawl4ai_dns refuses these names as crawl targets, so the egress policy is unchanged.
    """
    _lease(lease)
    return ("localhost", "127.0.0.1", "::1", NAME, f"{NAME}-{lease}")


def server_plan(
    lease: str, env_file: Path, config: Path, network: str, dns_file: Path
) -> tuple[str, ...]:
    """Create the sidecar. The caller starts it and removes it with remove_plan."""
    _lease(lease)
    _private_file(env_file, "Crawl4AI env file")
    if network != f"capbench-shell-{lease}":
        raise ValueError("Crawl4AI joins the run's shell network")
    if not config.is_absolute() or not dns_file.is_absolute():
        raise ValueError("mount absolute Crawl4AI config and DNS paths")
    mount = f"type=bind,src={config},dst={CONFIG_PATH},readonly"
    dns = f"type=bind,src={dns_file},dst=/opt/capbench/sitecustomize.py,readonly"
    names = ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")
    proxy = tuple(f"--env={name}={PROXY}" for name in names)
    bypass = ",".join(self_names(lease))
    direct = tuple(f"--env={name}={bypass}" for name in ("NO_PROXY", "no_proxy"))
    return (
        "docker",
        "create",
        "--name",
        f"{NAME}-{lease}",
        "--label",
        f"{LABEL}={lease}",
        "--network",
        network,
        "--network-alias",
        NAME,
        "--shm-size=1g",
        "--log-driver=none",
        "--env-file",
        str(env_file),
        "--env",
        f"CRAWL4AI_UPSTREAM_PROXY={PROXY}",
        "--env",
        "PYTHONPATH=/opt/capbench",
        "--mount",
        mount,
        "--mount",
        dns,
        *proxy,
        *direct,
        IMAGE,
    )


def remove_plan(lease: str) -> tuple[str, ...]:
    _lease(lease)
    return ("docker", "rm", "--force", "--volumes", f"{NAME}-{lease}")


def mcp_server(token: str) -> dict[str, object]:
    _token(token)
    return {
        "type": "sse",
        "url": f"http://{NAME}:{PORT}{_SSE_PATH}",
        "headers": {"Authorization": f"Bearer {token}"},
    }


def _call(argv: tuple[str, ...], run: Callable[..., str]) -> str:
    if argv[0] != "docker":
        raise ValueError("expected a docker command")
    return run(*argv[1:])


def _wait_for_mcp(run: Callable[..., str], name: str) -> None:
    # Docker start returns before the worker serves SSE. Probe inside the unexposed
    # sidecar so the bearer token stays in its environment and off the command line.
    probe = Path(__file__).with_name("crawl4ai_ready.py").read_text()
    try:
        status = run(
            "exec", name, "python3", "-I", "-c", probe, str(PORT), _SSE_PATH, str(_READY_SECONDS)
        )
    except subprocess.TimeoutExpired:
        raise InvalidRun("arm setup", "Crawl4AI MCP readiness probe timed out in Docker") from None
    except (OSError, ValueError, subprocess.SubprocessError):
        raise InvalidRun("arm setup", "Crawl4AI MCP readiness probe failed in Docker") from None
    if status == "timeout":
        raise InvalidRun("arm setup", f"Crawl4AI MCP readiness timed out after {_READY_SECONDS}s")
    if status != "ready":
        raise InvalidRun("arm setup", "Crawl4AI MCP readiness probe returned an unknown result")


@contextmanager
def running(
    lease: str, directory: Path, network: str, run: Callable[..., str] | None = None
) -> Iterator[str]:
    """Runner step: read the image config, start the sidecar, and remove it afterwards."""
    invoke = docker if run is None else run
    config = write_config(_call(shipped_argv(lease), invoke), directory)
    token = secrets.token_hex(16)
    write_env_file(directory, token)
    write_mcp_config(directory)
    dns = Path(__file__).with_name("crawl4ai_dns.py").resolve()
    _call(server_plan(lease, directory / "crawl4ai.env", config, network, dns), invoke)
    try:
        name = f"{NAME}-{lease}"
        _call(("docker", "start", name), invoke)
        _wait_for_mcp(invoke, name)
        yield token
    finally:
        _call(remove_plan(lease), invoke)
