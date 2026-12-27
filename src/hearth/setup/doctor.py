"""Actionable local diagnostics, including individual search-engine canaries."""

import asyncio
import shlex
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import psutil
from pydantic import ValidationError

from hearth import registry
from hearth.cache.store import SQLiteCache
from hearth.config import KEENABLE_ENGINE, Settings, hearth_home
from hearth.config.daemon_paths import paths
from hearth.config.github_auth import GitHubAuthStatus
from hearth.connected_browser.install import installation_state
from hearth.connected_browser.status import UNSUPPORTED, keepalive_detail, setup_step
from hearth.connected_browser.updates import FILTER_UPDATE
from hearth.daemon.client import ServiceClient
from hearth.daemon.lifecycle import ensure_running
from hearth.daemon.searxng_main import UNCONFINED
from hearth.egress.errors import browser_start_failure
from hearth.engine.browser.chrome import chrome_executable, discover_chrome
from hearth.engine.http_first.record import HostRecords
from hearth.engine.pdf import ocr as pdf_ocr
from hearth.fallback.report import credit_status, render_credits
from hearth.models import Frozen, ScrapeOptions, SearchOptions, SearchResponse
from hearth.search.health import coverage_issues, degraded
from hearth.search.ranker import model_applies, model_for_choice, packaged_model
from hearth.setup.agents import pinned_set, registered_tool_sets
from hearth.setup.check import Check
from hearth.setup.files import docker_problem
from hearth.setup.search_settings import search_settings_check
from hearth.setup.searxng_program import DEFAULT_URL, Program, runs_program
from hearth.setup.shell import command_line
from hearth.setup.stray_chrome import stray_pids
from hearth.tools.requests import Health, ScrapeRequest, SearchRequest
from hearth.tools.service_errors import DaemonUnavailable, ServiceError

# A first recognition took 30-35 s on 2026-11-18; the check waits well past that.
_OCR_CHECK_S = 90.0


class DoctorReport(Frozen):
    checks: tuple[Check, ...]
    exit_code: int

    @property
    def reader_ok(self) -> bool:
        return all(c.passed for c in self.checks if c.name in {"Chrome", "Daemon", "Cache"})

    @property
    def read_ok(self) -> bool:
        """The test read, which can also fail because of its site or the network."""
        return self.reader_ok and all(c.passed for c in self.checks if c.name == "Scrape canary")

    @property
    def search_problem(self) -> str | None:
        """Why web search does not work, if it was checked and does not."""
        search = (c for c in self.checks if c.name == "Web search")
        return next((c.detail for c in search if not c.passed), None)


_HEADLESS: dict[str, Any] = {
    "headless": True,
    "args": ["--enable-automation"],
    "ignore_default_args": [
        "--blink-settings=primaryHoverType=2,availableHoverTypes=2,"
        "primaryPointerType=4,availablePointerTypes=4"
    ],
}


async def _chrome_check(settings: Settings) -> Check:
    if sys.platform == "linux":
        from hearth.setup.linux_chrome import linux_chrome_check  # noqa: PLC0415

        return await linux_chrome_check(settings)
    from playwright.async_api import Error as PlaywrightError  # noqa: PLC0415
    from playwright.async_api import async_playwright  # noqa: PLC0415

    install = command_line(
        [
            sys.executable,
            "-m",
            "playwright",
            "install",
            "chromium",
        ]
    )
    if settings.browser.chrome_app is not None:
        remedy = "Set browser.chrome_app to an installed Chrome in Hearth config.toml."
    elif sys.platform == "darwin" and settings.browser.mode != "headless":
        remedy = "Install Google Chrome in /Applications to read pages that need a browser."
    elif sys.platform == "win32":
        remedy = f"Install Google Chrome, or run {install}, then run hearth setup."
    else:
        remedy = f"Run {install}, then run hearth setup."
    try:
        async with async_playwright() as playwright:
            if sys.platform == "win32":
                # The daemon starts the browser it finds: an installed Chrome, else Playwright's.
                selected = await asyncio.to_thread(
                    discover_chrome,
                    settings.browser.chrome_app,
                    Path(playwright.chromium.executable_path),
                )
                if selected is not None:
                    browser = await playwright.chromium.launch(
                        executable_path=str(selected),
                        chromium_sandbox=settings.browser.sandbox,
                        **_HEADLESS,
                    )
                    await browser.close()
                    return Check(name="Chrome", passed=True, detail=f"{selected} launched headless")
            else:
                if settings.browser.mode == "headless" and settings.browser.chrome_app is None:
                    browser = await playwright.chromium.launch(
                        chromium_sandbox=settings.browser.sandbox, **_HEADLESS
                    )
                    await browser.close()
                    return Check(
                        name="Chrome", passed=True, detail="Playwright headless Chromium launched"
                    )
                selected = await asyncio.to_thread(
                    discover_chrome,
                    settings.browser.chrome_app,
                    Path(playwright.chromium.executable_path),
                    platform=(sys.platform if settings.browser.mode != "headless" else "headless"),
                )
    except (ValueError, OSError, PlaywrightError) as exc:
        detail = next(iter(str(exc).splitlines()), type(exc).__name__)
        return Check(name="Chrome", passed=False, detail=f"{detail}. {remedy}")
    except Exception as exc:  # Playwright raises a bare one when its driver does not start.
        if (reason := browser_start_failure(exc)) is None:
            raise
        return Check(name="Chrome", passed=False, detail=f"{reason}. {remedy}")
    return Check(
        name="Chrome",
        passed=selected is not None,
        detail=str(selected) if selected else f"No browser found. {remedy}",
    )


def _loaded_policy_checks(health: Health | None) -> list[Check]:
    if health is None or len(health.policy_identity) != 2 or len(health.policy_rules) != 2:
        return [Check(name="Policy", passed=False, detail="Daemon loaded identity unavailable")]
    return [
        Check(
            name="Effective policy",
            passed=health.policy_error is None and bool(health.policy_hash),
            detail=f"sha256={health.policy_hash or 'unavailable'}",
        ),
    ] + [
        Check(
            name=f"{name} policy",
            passed=health.policy_error is None,
            detail=(
                f"{count} rules from {identity.path}; "
                f"exists={identity.exists}, size={identity.size}, mtime_ns={identity.mtime_ns}, "
                f"sha256={identity.sha256}; {health.policy_error or 'loaded'}"
            ),
        )
        for name, identity, count in zip(
            ("Machine", "Home"), health.policy_identity, health.policy_rules, strict=True
        )
    ]


async def _connected_warning(settings: Settings, daemon_ok: bool) -> Check | None:  # noqa: PLR0911
    sites = set(settings.connected_check_fallback.origins)
    sites.update(settings.connected_browser.login_fallback_origins)
    keepalive = settings.connected_keepalive.enabled
    any_site = settings.connected_any_site.enabled
    if sys.platform == "win32":
        return (
            Check(
                name="Connected browser",
                passed=True,
                warning=True,
                detail=UNSUPPORTED,
            )
            if sites or keepalive or any_site
            else None
        )
    stage = await asyncio.to_thread(installation_state, paths())
    if daemon_ok and stage == "staged":
        try:
            async with ServiceClient() as client:
                state = await client.request("GET", "/v1/browser/status")
            if isinstance(state, dict) and state.get("needs_resource_filter"):
                return Check(
                    name="Connected browser", passed=True, warning=True, detail=FILTER_UPDATE
                )
            if any_site and isinstance(state, dict):
                return Check(
                    name="Connected browser",
                    passed=True,
                    warning=not state.get("any_site_active"),
                    detail=str(
                        state.get("any_site_detail")
                        or "Restart the updated Hearth daemon for any-site mode."
                    ),
                )
            if keepalive and isinstance(state, dict):
                detail = state.get("keepalive_detail") or (
                    "The daemon has not confirmed keepalive. Restart the updated Hearth daemon."
                )
                return Check(
                    name="Connected browser",
                    passed=True,
                    warning=not state.get("kept"),
                    detail=str(detail),
                )
            if isinstance(state, dict) and state.get("connected"):
                return None
        except (DaemonUnavailable, ServiceError, OSError, ValueError):
            pass  # The daemon check above has the failure; show the offline setup step.
    if not sites and not keepalive and not any_site:
        return None
    if any_site:
        return Check(
            name="Connected browser",
            passed=True,
            warning=True,
            detail="Run hearth daemon start to accept the Chrome connection."
            if stage == "staged"
            else "Run hearth browser access on to stage the Chrome extension.",
        )
    if keepalive:
        detail = (
            "Keepalive is on. Start the Hearth daemon."
            if stage == "staged"
            else keepalive_detail(settings, {"connected": False}, stage)
        )
        return Check(name="Connected browser", passed=True, warning=True, detail=detail)
    return Check(
        name="Connected browser",
        passed=True,
        warning=True,
        detail=f"{len(sites)} listed automatic fallback site(s) need browser setup. "
        + setup_step(stage),
    )


def _stray_check(chrome_app: Path | None = None) -> Check:
    try:
        executable = chrome_executable(chrome_app.expanduser()) if chrome_app else None
        pids = stray_pids(
            paths().chrome_profiles.resolve(), executable.resolve() if executable else None
        )
        if not pids:
            detail = "None"
        elif sys.platform == "win32":
            detail = "To end: Stop-Process -Id " + ",".join(map(str, pids))
        else:
            detail = "To end: kill -TERM " + " ".join(map(str, pids))
        return Check(name="Stray hearth Chrome", passed=True, warning=bool(pids), detail=detail)
    except (OSError, psutil.Error, subprocess.TimeoutExpired) as exc:
        return Check(
            name="Stray hearth Chrome",
            passed=True,
            warning=True,
            detail=f"Process inventory unavailable ({type(exc).__name__})",
        )


async def _local_checks(settings: Settings) -> tuple[list[Check], bool]:
    checks = [await _chrome_check(settings)]
    daemon_ok = False
    try:
        health = await ensure_running()
        checks.append(
            Check(
                name="Daemon",
                passed=True,
                detail=f"PID {health.pid}, build {health.build_id}"
                if health
                else "Connected; listener is busy",
            )
        )
        checks.extend(_loaded_policy_checks(health))
        daemon_ok = health is not None and health.policy_error is None
    except (DaemonUnavailable, OSError, ValueError) as exc:
        checks.append(Check(name="Daemon", passed=False, detail=f"{exc}. Run hearth daemon start."))
    try:
        await SQLiteCache(settings=settings.cache).stats()
        checks.append(Check(name="Cache", passed=True, detail="SQLite cache is writable"))
    except (OSError, sqlite3.Error) as exc:
        remedy = (
            f"Make sure your account can write to {hearth_home()}."
            if sys.platform == "win32"
            else f"Run chmod u+rwx {shlex.quote(str(hearth_home()))}."
        )
        checks.append(Check(name="Cache", passed=False, detail=f"{exc}. {remedy}"))
    if warning := await _connected_warning(settings, daemon_ok):
        checks.append(warning)
    checks.extend(
        Check(name="Configuration", passed=True, warning=True, detail=note)
        for note in settings.tuning_warnings()
    )
    checks.append(await _github_check(daemon_ok))
    checks.append(await _credit_check(settings))
    checks.append(await asyncio.to_thread(_ocr_check))
    checks.append(await asyncio.to_thread(_http_first_check, settings))
    return checks, daemon_ok


def _http_first_check(settings: Settings) -> Check:
    """Which hosts are read over plain HTTP instead of Chrome; informative, never a failure."""
    if not settings.http_first.enabled:
        return Check(
            name="HTTP first", passed=True, detail="Off; HTML pages are rendered in Chrome"
        )
    try:
        hosts, trusted = HostRecords().counts()
    except (OSError, sqlite3.Error) as exc:
        detail = f"On; the host record could not be read ({type(exc).__name__})"
        return Check(name="HTTP first", passed=True, detail=detail)
    detail = f"On; {trusted} of {hosts} hosts with a record are read over plain HTTP"
    return Check(name="HTTP first", passed=True, detail=detail)


def _ocr_check() -> Check:
    """Whether scanned PDF pages can be read: a sample line recognised as a worker would."""
    missing = pdf_ocr.unavailable()
    if missing is not None:
        # It comes with hearth on macOS. Elsewhere it is an extra, or not offered.
        return Check(
            name="PDF OCR",
            passed=sys.platform != "darwin",
            detail=f"Unavailable: {missing}; scanned PDF pages come back without text",
        )
    try:
        engine = pdf_ocr.describe()
    except (ImportError, AttributeError, ValueError, OSError, subprocess.SubprocessError) as exc:
        return Check(name="PDF OCR", passed=False, detail=f"The engine did not load: {exc}")
    text, seconds = pdf_ocr.sample_check(_OCR_CHECK_S)
    if text is None:
        detail = f"{engine} did not read a test line within {seconds:g} s"
    elif text != pdf_ocr.SAMPLE:
        detail = f"{engine} misread a test line as {text!r}"
    else:
        detail = f"{engine} read a test line in {seconds:g} s"
    return Check(name="PDF OCR", passed=text == pdf_ocr.SAMPLE, detail=detail)


async def _github_check(daemon_ok: bool) -> Check:
    # The daemon may have been started by another client with a different environment.
    if daemon_ok:
        try:
            async with ServiceClient() as client:
                state = GitHubAuthStatus.model_validate(
                    await client.request("GET", "/v1/github/auth")
                )
            return Check(
                name="GitHub API",
                passed=True,
                warning=bool(state.source and not state.uses_token),
                detail=state.detail,
            )
        except (DaemonUnavailable, ServiceError, OSError, ValueError) as exc:
            detail = f"Daemon credential status unavailable ({type(exc).__name__})."
    else:
        detail = "Daemon credential status unavailable."
    return Check(name="GitHub API", passed=False, warning=True, detail=detail)


async def _credit_check(settings: Settings) -> Check:
    status = await credit_status(settings.fallback.firecrawl)
    return Check(
        name="Firecrawl credits",
        passed=status.error is None,
        detail=render_credits(status),
    )


async def _scrape_canary() -> Check:
    url = "https://example.com"
    started = time.monotonic()
    try:
        async with ServiceClient() as client:
            doc = await client.scrape(
                ScrapeRequest(
                    cwd=str(Path.cwd()), url=url, options=ScrapeOptions(fresh=True, fallback=False)
                )
            )
        detail = f"{url} tier={doc.tier} status={doc.status}"
        if doc.block:
            detail += f" ({doc.block.kind}); {doc.block.suggestion}"
        passed = doc.ok
    except (DaemonUnavailable, ServiceError, OSError, ValidationError) as exc:
        detail = f"{url} tier=unknown status=error; {exc}"
        passed = False
    elapsed = int((time.monotonic() - started) * 1000)
    if not passed:
        detail = detail.rstrip(".") + ". Run hearth daemon logs --lines 50."
    return Check(name="Scrape canary", passed=passed, detail=f"{detail} ({elapsed} ms)")


def _search_order(engines: tuple[str, ...], disabled: tuple[str, ...] = ()) -> Check:
    """Say which order default searches get, so a changed engine list is not silent."""
    others = tuple(e for e in engines if e != KEENABLE_ENGINE)
    lead = "" if others == engines else "Keenable first, in its own order. When it falls short: "
    model = packaged_model()
    if model is None:
        detail = "Formula order; the ranking model is missing"
    elif model_applies(model_for_choice(model, disabled), others, frozenset()):
        detail = f"Learned order (model trained {model.payload.trained})"
    else:
        detail = (
            "Formula order: the general engines differ from the ones the ranking model "
            f"was trained on ({', '.join(model.engines)})"
        )
    return Check(name="Search order", passed=True, detail=lead + detail)


async def _engine_canaries(client: ServiceClient, engines: tuple[str, ...]) -> list[Check]:
    checks: list[Check] = []
    next_canary = time.monotonic()
    for engine in engines:
        # A doctor run is deliberately paced to three canary queries per minute.
        await asyncio.sleep(max(0, next_canary - time.monotonic()))
        next_canary = time.monotonic() + 20
        response = await client.search(
            SearchRequest(
                cwd=str(Path.cwd()),
                query="python asyncio documentation",
                fresh=True,
                options=SearchOptions(engines=engine, max_results=3),
            )
        )
        passed = any(engine in result.engines for result in response.results)
        reason = "; ".join(e.reason or "unresponsive" for e in response.engines if not e.ok)
        checks.append(
            Check(
                name=f"Engine {engine}",
                passed=passed,
                detail="Canary returned results"
                if passed
                else (
                    reason or "No canary results; check or disable this engine in SearXNG settings"
                ),
            )
        )
    return checks


def _no_results(response: SearchResponse) -> str:
    failed = (e for e in response.engines if not e.ok)
    refused = "; ".join(f"{e.name}: {e.reason or 'no answer'}" for e in failed)
    return f"No results ({refused})." if refused else "No results."


_QUERY = "python asyncio documentation"


async def _search_check(
    settings: Settings, *, quick: bool, exhaustive: bool, optional_search: str | None
) -> list[Check]:
    if optional_search is not None:
        return [Check(name="Web search", passed=False, warning=True, detail=optional_search)]
    try:
        async with ServiceClient() as client:
            engines = await client.search_engines()
            others = tuple(e for e in engines if e != KEENABLE_ENGINE)
            checks = [
                Check(
                    name="SearXNG", passed=True, detail=f"Reachable; {len(others)} general engines"
                ),
                _search_order(engines, settings.search.disabled_engines),
            ]
            off = tuple(e for e in settings.search.disabled_engines if e != KEENABLE_ENGINE)
            minimum = 1 if off and len(others) == 1 else 2
            if len(others) < minimum:
                checks.append(
                    Check(
                        name="Web search",
                        passed=False,
                        detail="No eligible general engines after applying disabled_engines."
                        if off
                        else "Enable two general engines in SearXNG, then run hearth doctor.",
                    )
                )
            elif quick:
                checks.append(
                    Check(name="Web search", passed=True, detail="Configured; query skipped")
                )
            elif exhaustive:
                checks.extend(await _engine_canaries(client, engines))
                working = sum(c.passed for c in checks if c.name.startswith("Engine "))
                checks.append(
                    Check(
                        name="Web search",
                        passed=working >= minimum,
                        detail=f"{working} working engines; need at least {minimum}. "
                        "Run hearth setup to refresh the packaged engine list.",
                    )
                )
            else:
                result = await client.search(
                    SearchRequest(
                        cwd=str(Path.cwd()),
                        query=_QUERY,
                        fresh=True,
                        options=SearchOptions(max_results=5),
                    )
                )
                checks.append(
                    Check(
                        name="Web search",
                        passed=bool(result.results),
                        warning=bool(result.results) and degraded(result),
                        detail=(
                            "Limited search coverage: " + "; ".join(coverage_issues(result)) + "."
                            if result.results and degraded(result)
                            else "Sample query returned results"
                            if result.results
                            else _no_results(result)
                        ),
                    )
                )
            return checks
    except (DaemonUnavailable, ServiceError, OSError, ValidationError, ValueError) as exc:
        if isinstance(exc, ServiceError) and exc.status == 412:
            return [
                Check(
                    name="Web search",
                    passed=False,
                    detail="Could not verify the engine exclusions. Run hearth setup, or "
                    "remove the excluded engine definitions from your own SearXNG and restart it.",
                )
            ]
        if runs_program(hearth_home(), settings.search):
            remedy = "Run hearth setup."
            if Program(hearth_home()).state() == "missing":
                remedy = "Run hearth setup to install web search; it needs no Docker."
            elif isinstance(exc, ServiceError):
                remedy = f"{exc} {remedy}"
        elif (
            settings.search.searxng_url.rstrip("/") == DEFAULT_URL
            or (hearth_home() / "search/.env").exists()
        ):
            docker = await asyncio.to_thread(docker_problem)
            remedy = docker or "Run hearth setup to start local SearXNG."
        else:
            remedy = "Start your configured SearXNG server and run hearth doctor."
        return [
            Check(
                name="Web search",
                passed=False,
                detail=f"Unavailable ({type(exc).__name__}). {remedy}",
            )
        ]


def _unconfined_check(settings: Settings) -> Check | None:
    program = Program(hearth_home())
    if not runs_program(program.home, settings.search):
        return None
    try:
        reason = (program.control / UNCONFINED).read_text(encoding="utf-8")
    except OSError:
        return None
    detail = f"SearXNG runs without a sandbox, with all rights of your account ({reason})."
    return Check(name="Search sandbox", passed=True, warning=True, detail=detail)


def _offer_check() -> Check:
    """Whether the priced-offer kinds are installed (hearth/registry.py)."""
    detail = (
        "Priced-offer kinds loaded: hearth offers, and the offers tool with --tools all"
        if registry.present()
        else "Priced-offer kinds not installed: no offers tool or hearth offers command"
    )
    return Check(name="Offer kinds", passed=True, detail=detail)


async def diagnose(
    settings: Settings | None = None,
    *,
    quick: bool = False,
    exhaustive: bool = False,
    optional_search: str | None = None,
    skip_search: bool = False,
) -> DoctorReport:
    if settings is None:
        settings = await asyncio.to_thread(Settings)
    checks, daemon_ok = await _local_checks(settings)
    canary = await _scrape_canary() if daemon_ok else None
    if canary is not None:
        checks.append(canary)
    reader_error = (
        not daemon_ok
        or canary is None
        or not canary.passed
        or any(not c.passed for c in checks if c.name in {"Chrome", "Cache"})
    )
    if settings.search.disabled_engines and not skip_search:
        checks.append(
            Check(
                name="Engine choice",
                passed=True,
                detail="Off by choice: " + ", ".join(settings.search.disabled_engines),
            )
        )
    if not skip_search and optional_search is None:
        checks.append(await asyncio.to_thread(search_settings_check, settings.search))
    if daemon_ok and not skip_search:
        checks.extend(
            await _search_check(
                settings, quick=quick, exhaustive=exhaustive, optional_search=optional_search
            )
        )
    # A slow canary may outlive a PID. Inspect after all reads and browser launches.
    if not skip_search and (unconfined := _unconfined_check(settings)) is not None:
        checks.append(unconfined)  # after the search checks, which started SearXNG
    checks.append(await asyncio.to_thread(_stray_check, settings.browser.chrome_app))
    registrations = await asyncio.to_thread(registered_tool_sets, Path.home(), settings.mcp)
    checks.extend(
        Check(name="MCP tools", passed=True, detail=f"{agent} uses {tool_set}")
        for agent, tool_set in registrations
    )
    if (pinned := pinned_set(settings.mcp)) is not None:
        checks.append(Check(name="MCP tools", passed=True, detail=pinned))
    checks.append(_offer_check())
    search_error = any(c.name == "Web search" and not c.passed and not c.warning for c in checks)
    return DoctorReport(checks=tuple(checks), exit_code=int(reader_error or search_error))


def render_doctor(report: DoctorReport, *, compact: bool = False) -> str:
    lines = []
    for check in report.checks:
        if compact and check.passed and not check.warning:
            if check.name == "Chrome":
                lines.append(f"Reader browser: {check.detail}")
            elif check.name == "Scrape canary" and report.reader_ok:
                lines.append("Reader ready for scrape, map, crawl and library.")
            elif check.name == "Web search":
                lines.append(f"Web search ready. {check.detail}.")
            elif check.name == "GitHub API":
                lines.append(check.detail)
            elif check.name in {"MCP tools", "Offer kinds", "Engine choice"}:
                lines.append(f"{check.detail}.")
            continue
        label = "WARN" if check.warning else "PASS" if check.passed else "FAIL"
        lines.append(f"{label} {check.name}: {check.detail}")
    return "\n".join(lines)
