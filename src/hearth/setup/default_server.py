"""Whether what answers at the default search address is a server hearth set up."""

import subprocess

import httpx

from hearth.setup.searxng_program import DEFAULT_URL
from hearth.system.spawn import NO_WINDOW


def answers() -> bool:
    try:
        reply = httpx.get(f"{DEFAULT_URL}/config", trust_env=False, timeout=2)
        return reply.is_success and "engines" in reply.json()
    except (httpx.HTTPError, ValueError, TypeError):
        return False


def is_hearths() -> bool:
    """The container of a repository checkout. Any program can answer at that address, and
    searches that went there earlier prove nothing about it; only Docker's own list does."""
    port = DEFAULT_URL.rpartition(":")[2]
    names = (
        "org.hearth.settings-sha256",
        "com.docker.compose.service",
        "com.docker.compose.project",
    )
    shown = "\t".join(f'{{{{.Label "{name}"}}}}' for name in names)
    try:
        found = subprocess.run(  # noqa: S603
            ["docker", "ps", "--filter", f"publish={port}", "--format", shown],  # noqa: S607
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
            creationflags=NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return found.returncode == 0 and any(map(_made_by_hearth, found.stdout.splitlines()))


def _made_by_hearth(labels: str) -> bool:
    stamp, _, compose = labels.partition("\t")
    # Checkouts from before the stamp have only the names Compose gave.
    return bool(stamp) or compose.startswith("searxng\thearth")
