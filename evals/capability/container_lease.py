"""Recover exactly one batch's Docker resources, even after an uncatchable interruption."""

import fcntl
import hashlib
import json
import os
import re
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

LABEL = "org.hearth.capbench.lease"


def docker(*args: str, timeout: int = 60) -> str:
    run = subprocess.run(  # noqa: S603
        ["docker", *args],  # noqa: S607
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if run.returncode:
        raise ValueError(f"Docker {args[0]} failed: {run.stderr.strip()}")
    return run.stdout.strip()


def local_docker() -> None:
    endpoint = docker("context", "inspect", "--format", '{{(index .Endpoints "docker").Host}}')
    if not endpoint.startswith("unix://") or not os.environ.get("DOCKER_HOST", endpoint).startswith(
        "unix://"
    ):
        raise ValueError("the capability benchmark requires a local Docker socket")


def identity(batch: Path) -> str:
    return hashlib.sha256(os.fsencode(batch.resolve())).hexdigest()


def persist(batch: Path, token: str, daemon: str) -> None:
    # Sync the lease before creating its first Docker resource.
    marker = batch / "docker-lease.json"
    temp = marker.with_suffix(".new")
    with temp.open("w") as stream:
        json.dump({"batch": identity(batch), "token": token, "daemon": daemon}, stream)
        stream.flush()
        os.fsync(stream.fileno())
    temp.replace(marker)
    directory = os.open(batch, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def resources(token: str, *, networks: bool) -> dict[str, str]:
    allowed = (
        {f"capbench-{role}-{token}" for role in ("shell", "search", "egress")}
        if networks
        else {
            "capbench-searxng",
            "capbench-crawl4ai",
            "capbench-crawl4ai-config",
            *(f"capbench-{role}-{token}" for role in ("arm", "probe", "proxy", "mcp")),
        }
    )
    names = "{{.Name}}" if networks else "{{.Names}}"
    listing = docker(
        *(("network", "ls") if networks else ("ps", "-a")),
        "--no-trunc",
        "--filter",
        f"label={LABEL}={token}",
        "--format",
        "{{.ID}} " + names,
    )
    found = {}
    for item in listing.splitlines():
        ident, name = item.split()
        if not re.fullmatch(r"[a-f0-9]{64}", ident) or name not in allowed:
            raise ValueError("unexpected resource in benchmark Docker lease")
        found[ident] = name
    return found


def recover(batch: Path) -> None:
    marker = batch / "docker-lease.json"
    if not marker.exists():
        return
    record = json.loads(marker.read_bytes())
    token = record["token"]
    if record["batch"] != identity(batch) or not re.fullmatch(r"[a-f0-9]{32}", token):
        raise ValueError("Docker lease does not belong to this batch")
    local_docker()
    if docker("info", "--format", "{{.ID}}") != record["daemon"]:
        raise ValueError("resume the Docker lease on its original daemon")
    # Docker filters the exact immutable label, then we check the full names and remove by ID.
    # Containers go first, including an interrupted arm that is still using its network.
    for networks in (False, True):
        for ident in resources(token, networks=networks):
            try:
                docker(*(("network", "rm") if networks else ("rm", "--force", "--volumes")), ident)
            except ValueError:
                # An arm uses --rm; it can exit on its own between the listing and removal.
                if ident in resources(token, networks=networks):
                    raise
    marker.unlink()


@contextmanager
def batch_lock(batch: Path) -> Iterator[None]:
    with (batch / ".docker.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def recover_services(batch: Path) -> None:
    with batch_lock(batch):
        recover(batch)


@contextmanager
def service_lease(batch: Path) -> Iterator[str]:
    with batch_lock(batch):
        recover(batch)
        local_docker()
        token = uuid4().hex
        persist(batch, token, docker("info", "--format", "{{.ID}}"))
        try:
            yield token
        finally:
            recover(batch)
