"""Start the pinned Crawl4AI image on the run's shell network and stop it afterwards.

The mounted config is the image's own file with simulate_user set to false. That is a
labelled deviation from the shipped server config. The API token is generated per run.
"""

import difflib
import re
import secrets
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from evals.capability.container_lease import LABEL, docker
from evals.capability.containers import PROXY

_DIGEST = "50c6d7d2ab296572dfd5295dec2f4b877e35ed9a45de3644c134b7eedc7df11a"
IMAGE = f"unclecode/crawl4ai@sha256:{_DIGEST}"
NAME = "capbench-crawl4ai"
CONFIG_READER = "capbench-crawl4ai-config"
CONFIG_PATH = "/app/config.yml"
PORT = 11235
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
    patched, diff = without_simulate_user(shipped)
    path = directory / "crawl4ai-config.yml"
    path.write_text(patched)
    (directory / "crawl4ai-config.diff").write_text(diff)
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
        CONFIG_READER,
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


def server_plan(lease: str, token: str, config: Path, network: str) -> tuple[str, ...]:
    """Create the sidecar. The caller starts it and removes it with remove_plan."""
    _lease(lease)
    _token(token)
    if network != f"capbench-shell-{lease}":
        raise ValueError("Crawl4AI joins the run's shell network")
    if not config.is_absolute():
        raise ValueError("mount an absolute Crawl4AI config path")
    mount = f"type=bind,src={config},dst={CONFIG_PATH},readonly"
    names = ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")
    proxy = tuple(f"--env={name}={PROXY}" for name in names)
    return (
        "docker",
        "create",
        "--name",
        NAME,
        "--label",
        f"{LABEL}={lease}",
        "--network",
        network,
        "--shm-size=1g",
        "--log-driver=none",
        "--env",
        f"CRAWL4AI_API_TOKEN={token}",
        "--mount",
        mount,
        *proxy,
        IMAGE,
    )


def remove_plan() -> tuple[str, ...]:
    return ("docker", "rm", "--force", "--volumes", NAME)


def mcp_server(token: str) -> dict[str, object]:
    _token(token)
    return {
        "type": "sse",
        "url": f"http://{NAME}:{PORT}/mcp/sse",
        "headers": {"Authorization": f"Bearer {token}"},
    }


def _call(argv: tuple[str, ...], run: Callable[..., str]) -> str:
    if argv[0] != "docker":
        raise ValueError("expected a docker command")
    return run(*argv[1:])


@contextmanager
def running(
    lease: str, directory: Path, network: str, run: Callable[..., str] | None = None
) -> Iterator[str]:
    """Runner step: read the image config, start the sidecar, and remove it afterwards."""
    invoke = docker if run is None else run
    config = write_config(_call(shipped_argv(lease), invoke), directory)
    token = secrets.token_hex(16)
    _call(server_plan(lease, token, config, network), invoke)
    try:
        _call(("docker", "start", NAME), invoke)
        yield token
    finally:
        _call(remove_plan(), invoke)
