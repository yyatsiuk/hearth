"""Per-pass Docker networks and containers. All teardown uses IDs we just created."""

import hashlib
import http.client
import json
import re
import secrets
import socket
import subprocess
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path

import psutil
import yaml
from evals.capability.container_lease import LABEL, docker, service_lease

SEARXNG_PORT = 18182
SEARXNG_URL = f"http://127.0.0.1:{SEARXNG_PORT}"
SHELL_TAG = "capbench-claude:2.1.318"
PROXY = "http://capbench-egress:3128"
HERE = Path(__file__).resolve().parent


def search_pin(checkout: Path) -> dict[str, str]:
    settings = checkout / "searxng/settings.yml"
    compose = yaml.safe_load((checkout / "compose.yaml").read_bytes())
    image = compose["services"]["searxng"]["image"]
    if not re.fullmatch(r"searxng/searxng:[a-zA-Z0-9_.-]+", image):
        raise ValueError("expected a dated SearXNG image in the pinned commit")
    digests = json.loads(docker("image", "inspect", image, "--format", "{{json .RepoDigests}}"))
    for name in digests or []:
        if re.fullmatch(r"searxng/searxng@sha256:[a-f0-9]{64}", name):
            return {
                "searxng_image_digest": name,
                "searxng_settings_sha256": hashlib.sha256(settings.read_bytes()).hexdigest(),
            }
    raise ValueError("pull the pinned SearXNG image to record its repository digest")


def verify_search_pin(checkout: Path, pins: Mapping[str, object]) -> None:
    for key, value in search_pin(checkout).items():
        if pins.get(key) != value:
            raise ValueError(f"pin changed: {key}")


def shell_flags(network: str) -> list[str]:
    if not re.fullmatch(r"capbench-shell(?:-[a-f0-9]{32})?", network):
        raise ValueError("expected an isolated capability shell network")
    return [
        "--network",
        network,
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--log-driver=none",
        "--dns=127.0.0.1",
        *(f"--env={k}={PROXY}" for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")),
        "--env=NO_PROXY=",
        "--env=no_proxy=",
        "--env=ALL_PROXY=",
        "--env=all_proxy=",
    ]


# Docker's default address pools hold about 31 bridge networks, and each runner makes three.
# Each benchmark network takes its own /24 in 10.213.0.0/16, from a slot set by its name.
SUBNETS = "10.213"


def network(token: str, name: str, *flags: str) -> str:
    start = int(hashlib.sha256(name.encode()).hexdigest(), 16) % 256
    for step in range(256):
        subnet = f"{SUBNETS}.{(start + step) % 256}.0/24"
        try:
            docker(
                "network", "create", "--driver", "bridge", "--label", f"{LABEL}={token}",
                "--subnet", subnet, *flags, name,
            )  # fmt: skip
        except ValueError as error:
            if "overlap" not in str(error).lower():
                raise
            continue
        return name
    raise ValueError("no free benchmark subnet in 10.213.0.0/16")


def container(token: str, name: str, *args: str) -> str:
    return docker("create", "--name", name, "--label", f"{LABEL}={token}", *args)


def shell_network(image: str, token: str) -> str:
    try:
        inner = network(
            token,
            f"capbench-shell-{token}",
            "--internal",
            "--ipv6=false",
            "--opt",
            "com.docker.network.bridge.gateway_mode_ipv4=isolated",
        )
        outer = network(token, f"capbench-egress-{token}")
        proxy = container(
            token,
            f"capbench-proxy-{token}",
            "--network",
            inner,
            "--network-alias",
            "capbench-egress",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--read-only",
            "--log-driver=none",
            "--entrypoint",
            "python3",
            image,
            "-c",
            (HERE / "egress_proxy.py").read_text(),
            *(
                addr.address
                for iface in psutil.net_if_addrs().values()
                for addr in iface
                if addr.family == socket.AF_INET
            ),
        )
        docker("network", "connect", outer, proxy)
        docker("start", proxy)
        gateways = [
            cfg["Gateway"]
            for net in (inner, outer)
            for cfg in json.loads(
                docker("network", "inspect", net, "--format", "{{json .IPAM.Config}}")
            )
            if cfg.get("Gateway")
        ]
        # Resolve the real Docker Desktop gateway in the outward-facing container as well.
        resolver = (
            "import socket\nfor h in ('host.docker.internal','gateway.docker.internal'):\n"
            " try: print(*socket.gethostbyname_ex(h)[2])\n except socket.gaierror: pass"
        )
        gateways += docker("exec", proxy, "python3", "-c", resolver).split()
        probe = container(
            token,
            f"capbench-probe-{token}",
            *shell_flags(inner),
            "--entrypoint",
            "python3",
            image,
            "-c",
            (HERE / "container_probe.py").read_text(),
            *gateways,
        )
        docker("start", "--attach", probe)
        if docker("inspect", "--format", "{{.State.ExitCode}}", probe) != "0":
            raise ValueError("shell network probe failed")
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise ValueError(f"cc_shell requires a verified isolated network: {exc}") from exc
    return inner


def start_search(
    token: str, checkout: Path, pins: Mapping[str, object], *, fixed_port: bool = False
) -> str:
    verify_search_pin(checkout, pins)
    settings = (checkout / "searxng/settings.yml").resolve(strict=True)
    image = str(pins["searxng_image_digest"])
    backend = network(token, f"capbench-search-{token}")
    cid = container(
        token,
        f"capbench-searxng-{token}",
        "--network",
        backend,
        "--publish",
        # Let Docker allocate and bind in one operation. Benchmark 1 pins its port.
        f"127.0.0.1:{SEARXNG_PORT if fixed_port else ''}:8080",
        "--tmpfs",
        "/etc/searxng",
        "--tmpfs",
        "/var/cache/searxng",
        "--mount",
        f"type=bind,src={settings},dst=/etc/searxng/settings.yml,readonly",
        *(("--env", f"SEARXNG_BASE_URL={SEARXNG_URL}/") if fixed_port else ()),
        "--env",
        f"SEARXNG_SECRET={secrets.token_hex(32)}",
        "--log-driver=none",
        "--cap-drop=ALL",
        "--cap-add=CHOWN",
        "--cap-add=SETGID",
        "--cap-add=SETUID",
        "--cap-add=DAC_OVERRIDE",
        image,
    )
    docker("start", cid)
    if docker("inspect", "--format", "{{.Image}}", cid) != docker(
        "image", "inspect", image, "--format", "{{.Id}}"
    ):
        raise ValueError("running SearXNG image differs from pin")
    mounted = docker("exec", cid, "sha256sum", "/etc/searxng/settings.yml").split()[0]
    if mounted != pins["searxng_settings_sha256"]:
        raise ValueError("running SearXNG settings differ from pin")
    docker(
        "exec",
        cid,
        "sh",
        "-ec",
        "for i in $(seq 1 20); do wget -q -T 1 -O /dev/null http://127.0.0.1:8080/healthz "
        "&& exit 0; sleep 1; done; exit 1",
    )

    binding = json.loads(docker("inspect", "--format", "{{json .NetworkSettings.Ports}}", cid))
    match binding.get("8080/tcp"):
        case [{"HostIp": "127.0.0.1", "HostPort": str(value)}] if value.isdecimal():
            port = int(value)
        case _:
            raise ValueError("expected one private SearXNG port")
    if not 1 <= port <= 65535 or (fixed_port and port != SEARXNG_PORT):
        raise ValueError("running SearXNG port differs from benchmark configuration")
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        connection.request("GET", "/healthz")
        if connection.getresponse().status != 200:
            raise ValueError("benchmark SearXNG health check failed on its published port")
    finally:
        connection.close()
    return f"http://127.0.0.1:{port}"


@contextmanager
def pass_endpoints(
    runtime: Path, pins: Mapping[str, object], batch: Path, *, fixed_port: bool = False
) -> Iterator[tuple[str, str]]:
    with service_lease(batch) as token:
        url = start_search(token, runtime / "source", pins, fixed_port=fixed_port)
        yield shell_network(str(pins["image"]), token), url


@contextmanager
def pass_services(runtime: Path, pins: Mapping[str, object], batch: Path) -> Iterator[str]:
    with pass_endpoints(runtime, pins, batch, fixed_port=True) as (network, _):
        yield network
