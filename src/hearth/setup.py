"""One-time CLI setup for an installed tool or an editable checkout."""

import asyncio
import hashlib
import os
import shlex
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from hearth.config import Settings, hearth_home
from hearth.connected_browser.status import MODES
from hearth.doctor import _chrome_check, diagnose, render_doctor
from hearth.setup_files import SearchPlan, apply_plan, plan_search, setup_lock


def docker_problem() -> str | None:
    if not shutil.which("docker"):
        return "Install Docker with Compose and rerun hearth setup to enable search."
    for args, remedy in (
        (["docker", "compose", "version"], "Install the Docker Compose plugin"),
        (["docker", "info"], "Start Docker and check that 'docker info' succeeds"),
    ):
        try:
            result = subprocess.run(args, capture_output=True, timeout=15, check=False)  # noqa: S603
        except (OSError, subprocess.TimeoutExpired):
            return f"{remedy}, then rerun hearth setup."
        if result.returncode:
            return f"{remedy}, then rerun hearth setup."
    return None


def check_chrome() -> None:
    check = asyncio.run(_chrome_check(Settings()))
    if not check.passed:
        raise ValueError(f"Chrome check failed: {check.detail}")


def _registration(emit: Callable[[str], None]) -> None:
    # Preserve uv's stable launcher (including symlinks) and quote paths with spaces.
    command = ["--", str(Path(sys.argv[0]).absolute()), "mcp"]
    env = ["--env", f"HEARTH_HOME={hearth_home().resolve()}"] if "HEARTH_HOME" in os.environ else []
    emit("Run the line for your agent:")
    emit(shlex.join(["claude", "mcp", "add", "--scope", "user", "hearth", *env, *command]))
    emit(shlex.join(["codex", "mcp", "add", "hearth", *env, *command]))


def _plan() -> SearchPlan:
    return plan_search(
        hearth_home(), os.getenv("HEARTH_SEARXNG_PORT"), os.getenv("HEARTH_SEARCH__SEARXNG_URL")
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
        "--wait",
        "--wait-timeout",
        "120",
        "searxng",
    ]


def _start_search(emit: Callable[[str], None]) -> None:
    home = hearth_home()
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    with setup_lock(home / "search"):
        plan = _plan()
        apply_plan(plan)
        for line in plan.changes:
            emit(line)
        if not plan.changes:
            emit("Setup files already current; no files changed.")
        emit(f"Check SearXNG at {plan.url} (Compose project {plan.project})")
        env = os.environ.copy()
        env.pop("SEARXNG_SECRET", None)
        env["HEARTH_SEARXNG_PORT"] = str(plan.port)
        # Compose cannot detect a change inside a bind mount. The label also makes
        # a retry recreate the container after an interrupted settings upgrade.
        settings = plan.directory / "searxng/settings.yml"
        env["HEARTH_SETTINGS_SHA256"] = hashlib.sha256(settings.read_bytes()).hexdigest()
        try:
            subprocess.run(  # noqa: S603
                _compose(plan), cwd=plan.directory, env=env, check=True, timeout=180
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError(
                f"Could not start {plan.project}. Check Docker and port {plan.port}. "
                f"To change ports, update HEARTH_SEARXNG_PORT in {plan.directory / '.env'} "
                f"and search.searxng_url in {plan.config}, then rerun hearth setup."
            ) from exc


def _preview(emit: Callable[[str], None], doctor: str) -> None:
    emit("Check Chrome, docker compose version and docker info.")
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
    emit(shlex.join(_compose(plan)))
    emit(f"Run {doctor} (daemon, cache, test read, PDF OCR and search checks).")


def run_setup(*, dry_run: bool, quick: bool, emit: Callable[[str], None]) -> int:
    if sys.platform not in {"darwin", "linux"}:
        raise ValueError("Run hearth on macOS or try the experimental Linux installation.")
    if sys.platform == "linux":
        emit(
            "Linux uses sandboxed headless Chromium (Debian 13 arm64 and amd64 setup tested). "
            "Minimal Debian needs procps and libatomic1. "
            "Hidden Chrome, scanned-PDF OCR and hearth unlock require macOS."
        )
    doctor = "hearth doctor --quick" if quick else "hearth doctor"
    emit(MODES)
    if dry_run:
        _preview(emit, doctor)
        _registration(emit)
        return 0
    check_chrome()
    problem = docker_problem()
    if problem is None:
        _start_search(emit)
    else:
        emit(f"Skipping local search. {problem}")
    emit(f"Run {doctor}")
    report = asyncio.run(diagnose(quick=quick, optional_search=problem))
    emit(render_doctor(report))
    if report.exit_code:
        emit("Correct the failed checks above and rerun hearth setup.")
    elif problem and any(c.name == "SearXNG" and not c.passed for c in report.checks):
        emit(f"Reader ready for scrape, map, crawl and library. Search unavailable. {problem}")
    _registration(emit)
    return report.exit_code
