"""One-time CLI setup for an installed tool or an editable checkout."""

import asyncio
import os
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

import httpx

from hearth.config import Settings, hearth_home
from hearth.daemon.lifecycle import stop_daemon
from hearth.setup.agents import describe_other_agents, launcher, offer_registration
from hearth.setup.doctor import diagnose, render_doctor
from hearth.setup.files import (
    SearchPlan,
    apply_plan,
    docker_problem,
    plan_search,
    settings_stamp,
    setup_lock,
)
from hearth.setup.shell import command_line
from hearth.system.files import private_mode
from hearth.system.spawn import NO_WINDOW
from hearth.tools.service_errors import DaemonUnavailable

_SEARCH_COST = (
    "Local search uses Docker with Compose and downloads about 100 MB if the SearXNG image "
    "is missing. Skip it with --no-search."
)
_SKIP_SEARCH = "Skipping web search (--no-search)."


def _registration(emit: Callable[[str], None]) -> None:
    command = ["--", str(launcher()), "mcp"]
    env = ["--env", f"HEARTH_HOME={hearth_home()}"] if "HEARTH_HOME" in os.environ else []
    emit(
        "Run the line for your agent. It lists the core tools unless mcp.tools in config.toml "
        "names another set; append --tools all for every tool."
    )
    emit(command_line(["claude", "mcp", "add", "--scope", "user", "hearth", *env, *command]))
    emit(command_line(["codex", "mcp", "add", "hearth", *env, *command]))
    describe_other_agents(emit)


def _plan() -> SearchPlan:
    return plan_search(
        hearth_home(),
        os.getenv("HEARTH_SEARXNG_PORT"),
        os.getenv("HEARTH_SEARCH__SEARXNG_URL"),
        disabled_engines=Settings().search.disabled_engines,
    )


def _compose(plan: SearchPlan) -> list[str]:
    return [
        "docker",
        "compose",
        "--env-file",
        str(plan.directory / ".env"),
        "-f",
        str(plan.directory / "compose.yaml"),
        "-p",
        plan.project,
        "up",
        "-d",
        "searxng",
    ]


async def _wait_for_search(url: str, wait_s: float) -> None:
    # Docker's first scheduled probe is at 30 s. Check the published loopback port directly.
    async with asyncio.timeout(wait_s), httpx.AsyncClient(trust_env=False, timeout=1) as client:
        while True:
            try:
                if (await client.get(f"{url}/healthz")).is_success:
                    return
            except httpx.TransportError:
                pass  # The port can refuse or reset connections while SearXNG starts.
            await asyncio.sleep(0.25)


def _start_search() -> SearchPlan:
    home = hearth_home()
    home.mkdir(mode=private_mode(home), parents=True, exist_ok=True)
    with setup_lock(home.resolve()):
        plan = _plan()
        apply_plan(plan)
        if plan.create_config:
            # An earlier reader-only setup may already have started the daemon.
            try:
                asyncio.run(stop_daemon())
            except DaemonUnavailable as exc:
                raise ValueError("Run hearth daemon stop, then run hearth setup.") from exc
        env = os.environ.copy()
        env.pop("SEARXNG_SECRET", None)
        env["HEARTH_SEARXNG_PORT"] = str(plan.port)
        # Compose cannot detect a change inside a bind mount. The label also makes
        # a retry recreate the container after an interrupted settings upgrade.
        settings = plan.directory / "searxng/settings.yml"
        env["HEARTH_SETTINGS_SHA256"] = settings_stamp(settings.read_bytes())
        deadline = time.monotonic() + 145
        try:
            subprocess.run(  # noqa: S603
                _compose(plan),
                cwd=plan.directory,
                env=env,
                check=True,
                timeout=145,
                capture_output=True,
                creationflags=NO_WINDOW,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError(
                f"Could not start {plan.project}. Check Docker and port {plan.port}. "
                f"To change ports, update HEARTH_SEARXNG_PORT in {plan.directory / '.env'} "
                f"and search.searxng_url in {plan.config}, then rerun hearth setup."
            ) from exc
        try:
            asyncio.run(_wait_for_search(plan.url, min(120, deadline - time.monotonic())))
        except TimeoutError as exc:
            raise ValueError(
                f"{plan.project} did not answer at {plan.url}/healthz in time."
            ) from exc
        return plan


def _preview(emit: Callable[[str], None], doctor: str, *, no_search: bool) -> None:
    if no_search:
        emit(_SKIP_SEARCH)
        emit("Check the reader.")
        return
    if _configured_backend():
        emit("Use the configured SearXNG. Docker is not needed on this machine.")
        emit(f"Run {doctor}.")
        return
    engine = "Docker Desktop" if sys.platform == "win32" else "Docker Engine"
    emit(f"Check Chrome, Docker Compose and {engine}.")
    emit(_SEARCH_COST)
    emit("Without running Docker and Compose: skip the local search service and check the reader.")
    plan = _plan()
    emit(f"With Docker: prepare {plan.directory} for {plan.url}")
    for line in plan.changes:
        emit(line)
    if not plan.create_env:
        emit(f"Keep {plan.directory / '.env'}")
    if not plan.create_config:
        emit(f"Keep {plan.config}" if plan.config.exists() else f"Use defaults; omit {plan.config}")
    for asset in plan.assets:
        if asset.action == "Keep":
            emit(f"Keep {asset.path}")
    emit(command_line(_compose(plan)))
    emit(f"Wait for {plan.url}/healthz (up to 120 seconds).")
    emit(f"Run {doctor} (daemon, cache, test read, PDF OCR and search checks).")


def _configured_backend() -> bool:
    return (
        not (hearth_home() / "search/.env").exists()
        and os.getenv("HEARTH_SEARXNG_PORT") is None
        and (
            os.getenv("HEARTH_SEARCH__SEARXNG_URL") is not None
            or Settings().search.searxng_url.rstrip("/") != "http://127.0.0.1:8081"
        )
    )


def _offer(emit: Callable[[str], None], *, dry_run: bool) -> None:
    if dry_run:
        _registration(emit)
    elif sys.stdin.isatty() and sys.stdout.isatty():
        try:
            offer_registration(Path.home(), emit, input)
        except KeyboardInterrupt:
            emit("Agent registration cancelled.")
    else:
        emit("Connect an agent by running hearth setup --register in a terminal.")


def run_setup(
    *,
    dry_run: bool,
    quick: bool,
    emit: Callable[[str], None],
    register: bool = False,
    no_search: bool = False,
) -> int:
    if register:
        _offer(emit, dry_run=dry_run)
        return 0
    if sys.platform not in {"darwin", "linux", "win32"}:
        raise ValueError(
            "Run hearth on macOS or Windows, or try the experimental Linux installation."
        )
    doctor = "hearth doctor --quick" if quick else "hearth doctor"
    if dry_run:
        _preview(emit, doctor, no_search=no_search)
        _offer(emit, dry_run=True)
        return 0
    problem = None
    if no_search:
        emit(_SKIP_SEARCH)
    elif not _configured_backend():
        emit(_SEARCH_COST)
        problem = docker_problem()
        if problem is None:
            try:
                plan = _start_search()
                emit(f"SearXNG is listening at {plan.url} (Compose project {plan.project}).")
            except ValueError as exc:
                problem = str(exc)
    report = asyncio.run(diagnose(quick=quick, optional_search=problem, skip_search=no_search))
    emit(render_doctor(report, compact=True))
    if sys.platform != "win32":
        emit("Optional: hearth browser access on enables signed-in reads through your Chrome.")
    if not report.exit_code:
        _offer(emit, dry_run=False)
    return report.exit_code
