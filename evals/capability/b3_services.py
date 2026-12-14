"""Start and stop the bridge, relay, sidecar and clean home for one arm."""

from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
from pathlib import Path

from evals.capability.b3_home import native_socket, restore_clean
from evals.capability.b3_rivals import tavily_files
from evals.capability.commands import B3_CC_HEARTH, CONNECTED_HEARTH, Pins, hearth_stdio
from evals.capability.crawl4ai import running
from evals.capability.mcp_bridge import MCP_ALIAS, StdioSpec, relay_plan, serve
from evals.capability.playwright_arm import extension_argv, extension_env, profile_directory

HEARTH = CONNECTED_HEARTH | {"cc_hearth_public", "cc_hearth_installed"}
BRIDGE = frozenset({*B3_CC_HEARTH, "cc_playwright_ext"})
Docker = Callable[..., str]


@dataclass(frozen=True)
class Armed:
    pins: Pins
    shared: Path


@dataclass(frozen=True)
class Service:
    arm: str
    pins: Pins
    runtime: Path
    home: Path
    work: Path
    snapshot: Path
    local_state: Path | None = None


def lease_of(network: str) -> str:
    token = network.removeprefix("capbench-shell-")
    if len(token) != 32 or token == network:
        raise ValueError("expected the run shell network")
    return token


def _spec(arm: str, runtime: Path, home: Path, local_state: Path | None) -> StdioSpec:
    if arm != "cc_playwright_ext":
        return hearth_stdio(runtime, home, connected=arm in CONNECTED_HEARTH)
    if local_state is None:
        raise ValueError("Playwright extension needs Chrome Local State")
    argv = extension_argv(profile_directory(local_state))
    return StdioSpec(argv[0], tuple(argv[1:]), extension_env())


def _bridge(pins: Pins, spec: StdioSpec, run: Docker, stack: ExitStack, bridge: object) -> str:
    endpoint = stack.enter_context(bridge(spec))  # type: ignore[operator]
    lease = lease_of(pins.network)
    for step in relay_plan(pins.image, lease, endpoint.port):
        run(*step[1:])
    stack.callback(lambda: run("rm", "-f", f"{MCP_ALIAS}-{lease}"))
    url: str = endpoint.container_url
    return url


@contextmanager
def arm_services(
    service: Service,
    *,
    run: Docker,
    bridge: object = serve,
    stop: Callable[[Path], None] = lambda _path: None,
) -> Iterator[Armed]:
    """Prepare one arm. Leaving the block stops whatever this call started."""
    shared = service.work / "scratch"
    shared.mkdir(mode=0o700, parents=True, exist_ok=True)
    with ExitStack() as stack:
        if service.arm in HEARTH:
            restore_clean(service.home, service.snapshot, stop, service.pins.searxng_url)
            if service.arm in CONNECTED_HEARTH:
                stack.enter_context(native_socket(service.home))
            stack.callback(stop, service.home)
        current = service.pins
        if service.arm in BRIDGE:
            spec = _spec(service.arm, service.runtime, service.home, service.local_state)
            url = _bridge(service.pins, spec, run, stack, bridge)
            current = replace(current, mcp_url=url)
        if service.arm == "cc_crawl4ai":
            token = stack.enter_context(
                running(lease_of(service.pins.network), service.work, service.pins.network, run=run)
            )
            current = replace(
                current,
                mcp_token=token,
                mcp_env=str((service.work / "crawl4ai.env").resolve()),
                mcp_config=str((service.work / "crawl4ai-mcp.json").resolve()),
            )
        if service.arm == "cc_tavily":
            env, config = stack.enter_context(tavily_files(service.work))
            current = replace(current, mcp_env=str(env), mcp_config=str(config))
        yield Armed(current, shared)
