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
from hearth.config.private_files import private_directory
from hearth.daemon.lifecycle import stop_daemon
from hearth.engine.pdf import ocr as pdf_ocr
from hearth.setup import default_server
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
from hearth.setup.own_chrome import ask_own_chrome, connect_store_copy, should_ask
from hearth.setup.searxng_install import install
from hearth.setup.searxng_program import (
    DEFAULT_URL,
    VERSION,
    Program,
    runs_program,
    supported,
    uses_docker,
)
from hearth.setup.shell import command_line
from hearth.system.files import private_mode
from hearth.system.spawn import NO_WINDOW
from hearth.tools.service_errors import DaemonUnavailable

_SEARCH_COST = (
    "Local search uses Docker with Compose and downloads about 100 MB if the SearXNG image "
    "is missing. Skip it with --no-search."
)
_PROGRAM_COST = (
    f"Web search: hearth downloads SearXNG {VERSION} from github.com and its packages from PyPI "
    "(about 35 MB, 130 MB on disk) and runs it on this machine. Skip it with --no-search."
)
_LEAVE_DOCKER = (
    "Search no longer needs Docker. To leave it: "
    "https://github.com/yyatsiuk/hearth/blob/main/docs/USAGE.md#leave-docker"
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


def _stop_daemon() -> None:
    try:
        asyncio.run(stop_daemon())
    except DaemonUnavailable as exc:
        raise ValueError("Run hearth daemon stop, then run hearth setup.") from exc


def _install_program(emit: Callable[[str], None]) -> str | None:
    """Make hearth's own SearXNG ready; the daemon starts it with the first search."""
    home = hearth_home()
    home.mkdir(mode=private_mode(home), parents=True, exist_ok=True)
    program = Program(home.resolve())
    try:
        with setup_lock(program.home):
            if not program.chosen:
                if (seen := default_server.answers()) and default_server.is_hearths():
                    emit(f"Search keeps using the SearXNG at {DEFAULT_URL}.")
                    return None
                if seen:
                    emit(
                        f"A server answers at {DEFAULT_URL}. hearth does not use it; if it is "
                        f'yours, set searxng_url = "{DEFAULT_URL}" under [search] in '
                        f"{home / 'config.toml'} and run hearth setup again."
                    )
                private_directory(program.control)
                _stop_daemon()  # one that runs would go on asking the default address
            if program.state() != "current":
                emit(_PROGRAM_COST)
                # A running daemon holds the old program, or none.
                install(program, _stop_daemon)
    except (ValueError, OSError) as exc:
        if program.state() != "outdated":
            return str(exc)
        emit(f"{exc} Search keeps the SearXNG installed before.")
        return None
    emit(f"SearXNG {VERSION} is installed. hearth starts and stops it by itself.")
    return None


def _start_container(emit: Callable[[str], None]) -> str | None:
    emit(_SEARCH_COST)
    problem = docker_problem()
    if problem is None:
        try:
            plan = _start_search()
            emit(f"SearXNG is listening at {plan.url} (Compose project {plan.project}).")
        except ValueError as exc:
            problem = str(exc)
    if supported():
        emit(_LEAVE_DOCKER)
    return problem


def _start_search() -> SearchPlan:
    home = hearth_home()
    home.mkdir(mode=private_mode(home), parents=True, exist_ok=True)
    with setup_lock(home.resolve()):
        plan = _plan()
        apply_plan(plan)
        if plan.create_config:
            # An earlier reader-only setup may already have started the daemon.
            _stop_daemon()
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
        emit("Use the configured SearXNG. Nothing is installed for search.")
        emit(f"Run {doctor}.")
        return
    if _own_program():
        _preview_program(emit, doctor)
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


def _preview_program(emit: Callable[[str], None], doctor: str) -> None:
    program = Program(hearth_home().resolve())
    emit("Check Chrome.")
    if program.state() == "current":
        emit(f"Keep SearXNG {VERSION} in {program.folder}")
    else:
        emit(_PROGRAM_COST)
        emit(f"Put it in {program.folder}.")
        if not program.chosen:
            emit(f"Keep a SearXNG at {DEFAULT_URL} instead if a hearth checkout made it.")
        emit("Stop hearth's daemon if it runs; the next call starts it again.")
    emit(f"Run {doctor} (daemon, cache, test read, PDF OCR and search checks).")


def _own_program() -> bool:
    return runs_program(hearth_home(), Settings().search)


def _configured_backend() -> bool:
    if uses_docker(hearth_home()):
        return False
    search = Settings().search
    if supported():
        return "searxng_url" in search.model_fields_set
    return (
        os.getenv("HEARTH_SEARCH__SEARXNG_URL") is not None
        or search.searxng_url.rstrip("/") != DEFAULT_URL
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


def _prepare_scans(emit: Callable[[str], None]) -> None:
    """Have macOS compile its text recognition model now, not at the first scan; no waiting."""
    if sys.platform != "darwin" or pdf_ocr.unavailable() is not None:
        return
    pdf_ocr.start_warm_up()
    emit(
        "Preparing this Mac to read scanned pages in the background; "
        "the first time it may take up to a minute."
    )


def run_setup(
    *,
    dry_run: bool,
    quick: bool,
    emit: Callable[[str], None],
    register: bool = False,
    no_search: bool = False,
    from_store: bool = False,
) -> int:
    if register:
        _offer(emit, dry_run=dry_run)
        return 0
    if sys.platform not in {"darwin", "linux", "win32"}:
        raise ValueError("Run hearth on macOS, Linux or Windows.")
    doctor = "hearth doctor --quick" if quick else "hearth doctor"
    if dry_run:
        _preview(emit, doctor, no_search=no_search)
        _offer(emit, dry_run=True)
        if from_store:
            emit("Turn on reads through your Chrome and wait for its Hearth extension.")
        return 0
    problem, failed = None, False
    if no_search:
        emit(_SKIP_SEARCH)
    elif not _configured_backend():
        own = _own_program()
        problem = _install_program(emit) if own else _start_container(emit)
        failed = own and problem is not None
    report = asyncio.run(diagnose(quick=quick, optional_search=problem, skip_search=no_search))
    emit(render_doctor(report, compact=True))
    _prepare_scans(emit)  # after the checks, whose sample line may have prepared it already
    ask = not from_store and should_ask(emit, ready=report.reader_ok)
    if report.reader_ok:
        # An agent can read pages now; it gets search from the same entry once that works.
        _offer(emit, dry_run=False)
    if report.reader_ok and (report.exit_code or failed) and report.search_problem:
        emit(
            f"{'Page reading works. ' if report.read_ok else ''}Web search does not work yet: "
            f"{report.search_problem.rstrip('.')}. To try it again, run hearth setup."
        )
    if from_store:
        connect_store_copy(emit)
    elif ask:
        ask_own_chrome(emit)
    return report.exit_code or int(failed)
