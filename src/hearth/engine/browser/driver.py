"""Own an honest Chrome instance, never the user's existing browser."""

from __future__ import annotations

import asyncio
import errno
import json
import logging
import os
import re
import sys
import tempfile
from collections.abc import AsyncIterator, Collection, Coroutine
from contextlib import AsyncExitStack, asynccontextmanager, nullcontext, suppress
from pathlib import Path
from typing import Any

import psutil
from playwright.async_api import (
    Browser,
    BrowserContext,
    Error,
    Page,
    Playwright,
    ProxySettings,
    async_playwright,
)

from hearth.cleanup import finish_cleanup
from hearth.config import BrowserSettings, paths
from hearth.egress.browser_errors import browser_error_label
from hearth.egress.errors import browser_start_failure
from hearth.engine.browser.chrome import (
    BROWSER_NAMES,
    chrome_executable,
    discover_chrome,
    runs_hidden,
)
from hearth.engine.snapshot.direct_line import DirectLine, open_line, reach
from hearth.reading.request_budget import current_budget
from hearth.system.files import remove_tree
from hearth.system.processes import (
    arguments,
    descendants,
    is_running,
    matching,
    orphaned,
    plain_name,
)
from hearth.system.virtual_display import VirtualDisplay, open_display

log = logging.getLogger(__name__)
_CLOSE_TIMEOUT_S = 2.0
# The private screen on Linux. Chrome's window has the viewport's size and fits inside.
_SCREEN = (1920, 1080)


def _routing_args(proxied: bool) -> list[str]:
    # QUIC and non-proxied WebRTC UDP cannot go through the reader's TCP relay.
    if proxied:
        return ["--disable-quic", "--webrtc-ip-handling-policy=disable_non_proxied_udp"]
    return []


def _system_args(settings: BrowserSettings) -> list[str]:
    """What Chrome needs on this system, which Playwright adds only to its own launches."""
    arguments = [] if settings.sandbox else ["--no-sandbox"]
    if sys.platform == "linux":
        # The person's keyring could ask them for its password, and containers give /dev/shm
        # 64 MB, too little for a large page.
        arguments += ["--password-store=basic", "--disable-dev-shm-usage"]
    return arguments


def hidden_launch_args(
    profile: Path,
    settings: BrowserSettings,
    *,
    proxied: bool = False,
) -> list[str]:
    return [
        f"--user-data-dir={profile}",
        "--enable-automation",
        "--no-first-run",
        "--no-default-browser-check",
        # Throwaway profiles encrypt their cookies with a mock key, as under Playwright's own
        # launch, instead of reading the person's "Chrome Safe Storage" login-keychain secret.
        "--use-mock-keychain",
        # Each read creates its own context/page; an unused startup window delays cold reads.
        "--no-startup-window",
        # Match Playwright's background-network suppression for the manually launched browser.
        "--disable-background-networking",
        # Playwright 1.65 also suppresses these independent search-engine startup requests.
        # Chrome tries a plain-http address over https first and falls back to http when that
        # fails (HTTPS-Upgrades, kept). HTTPS-First balanced mode ("Always use secure
        # connections", on by default in recent Chrome) instead stops the fallback with
        # net::ERR_BLOCKED_BY_CLIENT to ask a person, and no one can answer in this hidden
        # window: http://caltrans.ca.gov/..., a host without https that redirects to
        # https://dot.ca.gov/..., failed so (2026-11-30, Chrome 158). Playwright's own launch
        # disables the auto-enable switch for the same reason; the second name also covers
        # balanced mode's heuristics. A second --disable-features would replace this one.
        "--disable-features=AimEnabled,PreconnectToSearch,"
        "HttpsFirstBalancedModeAutoEnable,HttpsFirstBalancedMode",
        "--disable-background-timer-throttling",
        "--disable-backgrounding-occluded-windows",
        "--disable-renderer-backgrounding",
        f"--window-size={settings.viewport_width},{settings.viewport_height}",
        *_routing_args(proxied),
        *_system_args(settings),
    ]


def devtools_socket_url(profile: Path) -> str | None:
    """Read Chrome's browser WebSocket from its private profile during startup."""
    try:
        lines = (profile / "DevToolsActivePort").read_text(encoding="utf-8").splitlines()
    except (FileNotFoundError, PermissionError):  # Windows refuses a file Chrome is writing.
        return None
    if (
        len(lines) != 2
        or not re.fullmatch(r"[0-9]{1,5}", lines[0])
        or not 0 < int(lines[0]) <= 65535
        or not re.fullmatch(r"/devtools/browser/[a-zA-Z0-9-]+", lines[1])
    ):
        return None  # Chrome can still be writing the file.
    return f"ws://127.0.0.1:{lines[0]}{lines[1]}"


async def _bounded_close(cleanup: Coroutine[object, object, None], name: str) -> bool:
    task = asyncio.create_task(cleanup)
    done, _ = await asyncio.wait({task}, timeout=_CLOSE_TIMEOUT_S)
    if task in done:
        task.result()
        return True
    task.cancel()
    # A broken transport may ignore cancellation; do not let it retain the manager lock.
    task.add_done_callback(lambda finished: None if finished.cancelled() else finished.exception())
    log.warning("Timed out closing %s", name)
    return False


def _stop_helpers(helpers: tuple[psutil.Process, ...]) -> None:
    for helper in helpers:
        with suppress(psutil.Error):
            helper.kill()  # psutil checks the process creation time again first


def _process_profile(process: psutil.Process) -> Path | None:
    # ps flattens argv; kernel argument boundaries preserve profile paths containing spaces.
    try:
        args = arguments(process)[1:]
    except psutil.NoSuchProcess:
        # Only a confirmed exit is safe to ignore when deciding to remove a profile.
        return None
    if any(arg.startswith("--type=") for arg in args):
        return None
    for arg in args:
        if arg.startswith("--user-data-dir="):
            return Path(arg.removeprefix("--user-data-dir=")).resolve()
    return None


async def reap_orphans(names: Collection[str] = BROWSER_NAMES) -> None:
    """Only a marked hearth profile with a dead owner may be reaped."""
    prefix = paths().chrome_profiles.resolve()
    for process in await asyncio.to_thread(matching, "--user-data-dir=.*hearth-", names):
        try:
            if not orphaned(process):
                continue
            profile = await asyncio.to_thread(_process_profile, process)
            if (
                profile is None
                or profile.parent != prefix
                or not profile.name.startswith("hearth-")
            ):
                continue
            owner = json.loads((profile / "hearth-owner.json").read_text(encoding="utf-8"))
            if is_running(int(owner["pid"])) or not orphaned(process):
                continue
            process.terminate()
            log.info("Reaped orphaned hearth Chrome pid=%s", process.pid)
        except (ValueError, OSError, KeyError, psutil.Error) as exc:
            log.debug("Could not inspect orphan candidate: %s", type(exc).__name__)


def remove_dead_profiles(root: Path) -> None:
    """Delete marked profiles whose owner is gone; Windows may have kept them in use at exit."""
    for marker in root.glob("hearth*/hearth-owner.json"):
        profile = marker.parent
        # Kept recovery profiles carry the marker of their last owner and outlive it.
        if profile.name.startswith("hearth-keep-"):
            continue
        try:
            record = marker.read_text(encoding="utf-8")
            pid = json.loads(record)["pid"]
            if type(pid) is int and pid > 0 and not is_running(pid):
                try:
                    remove_tree(profile)
                except OSError:
                    # A half-deleted folder without its marker would never be found again.
                    if profile.is_dir() and not marker.exists():
                        marker.write_text(record, encoding="utf-8")
                    raise
        except (OSError, ValueError, KeyError, TypeError) as exc:
            log.debug("Could not remove a leftover profile: %s", type(exc).__name__)


class ChromeManager:
    def __init__(
        self,
        settings: BrowserSettings | None = None,
        *,
        proxied: bool = False,
        slots: asyncio.Semaphore | None = None,
    ) -> None:
        self.settings = settings or BrowserSettings()
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None
        # Beside Playwright, where this Chrome has a port; no read waits for it to open.
        self._line: asyncio.Task[DirectLine | None] | None = None
        self._profile: Path | None = None
        self._keep_profile = False
        self._process: psutil.Process | None = None
        self._display: VirtualDisplay | None = None
        self.screen_problem: str | None = None
        self._proxied = proxied
        self._lock = asyncio.Lock()
        self._slots = slots if slots is not None else asyncio.Semaphore(self.settings.max_tabs)
        self._active = 0
        self._unsafe = False
        self._idle_task: asyncio.Task[None] | None = None

    @property
    def _pid(self) -> int | None:
        return self._process.pid if self._process is not None else None

    async def _launch(self) -> Browser:
        if self._playwright is None:
            await reap_orphans(self._browser_names())
            if sys.platform == "win32":
                await asyncio.to_thread(remove_dead_profiles, paths().chrome_profiles)
            await self._start_playwright()
        assert self._playwright is not None
        try:
            return await self._launch_chrome()
        except Error as exc:
            if reason := browser_start_failure(exc):
                raise RuntimeError(reason) from exc
            raise

    async def _launch_chrome(self) -> Browser:
        assert self._playwright is not None
        if not await self._has_screen():
            executable = self._headless_executable()
            try:
                return await self._playwright.chromium.launch(
                    headless=True,
                    chromium_sandbox=self.settings.sandbox,
                    executable_path=str(executable) if executable else None,
                    args=["--enable-automation", *_routing_args(self._proxied)],
                    ignore_default_args=[
                        "--blink-settings=primaryHoverType=2,availableHoverTypes=2,"
                        "primaryPointerType=4,availablePointerTypes=4"
                    ],
                )
            except BaseException:
                # A cancelled launch may have reached the driver before it returned a browser.
                await finish_cleanup(self._stop_playwright())
                raise
        try:
            return await self._launch_hidden()
        except BaseException:
            # Cancellation and failed attachment still leave a launched OS process to reclaim.
            await finish_cleanup(self._close_browser())
            raise

    @property
    def windowed(self) -> bool:
        """Whether the running Chrome has a window, seen or not."""
        return self._profile is not None

    async def _has_screen(self) -> bool:
        """Whether Chrome gets a window. On Linux this starts the private screen for it."""
        if not runs_hidden(self.settings):
            return False
        if sys.platform != "linux":
            return True
        width, height = _SCREEN
        try:
            self._display = await open_display(
                max(width, self.settings.viewport_width),
                max(height, self.settings.viewport_height),
            )
        except OSError as exc:
            self.screen_problem = str(exc)  # for hearth doctor
            log.warning("No private screen for Chrome; headless: %s", type(exc).__name__)
            return False
        return True

    def _screen_args(self) -> list[str]:
        # Chrome looks for a Wayland desktop by itself, even when no variable names one, and
        # would open its window there.
        return ["--ozone-platform=x11"] if self._display else []

    def _screen_environment(self) -> dict[str, Any] | None:
        """The environment that ties Chrome to its private screen; None keeps our own."""
        return dict(self._display.environment) if self._display else None

    async def _start_playwright(self) -> None:
        starting = asyncio.create_task(async_playwright().start())
        try:
            self._playwright = await asyncio.shield(starting)
        except asyncio.CancelledError:
            # The driver's process already runs, and only a driver that has started can be
            # stopped. Keep it: the next read uses it, or closing this manager ends it.
            await finish_cleanup(self._adopt(starting))
            raise
        except Exception as exc:
            if reason := browser_start_failure(exc):
                raise RuntimeError(reason) from exc
            raise

    async def _adopt(self, starting: asyncio.Task[Playwright]) -> None:
        await asyncio.wait({starting}, timeout=_CLOSE_TIMEOUT_S)
        if starting.done() and not starting.cancelled() and starting.exception() is None:
            self._playwright = starting.result()
        else:
            starting.cancel()

    def _browser_names(self) -> frozenset[str]:
        """The program names this manager's Chrome can have, an override included."""
        if self.settings.chrome_app is None:
            return BROWSER_NAMES
        return BROWSER_NAMES | {plain_name(self.settings.chrome_app)}

    def _headless_executable(self) -> Path | None:
        """The browser to hand Playwright, or None to let Playwright choose its own."""
        assert self._playwright is not None
        if sys.platform != "darwin":
            # Most machines have Chrome, Edge or Chromium, so no browser needs downloading.
            bundled = Path(self._playwright.chromium.executable_path)
            selected = discover_chrome(self.settings.chrome_app, bundled)
            if selected is None or (self.settings.chrome_app is None and selected == bundled):
                return None
        elif self.settings.chrome_app is not None:
            selected = discover_chrome(self.settings.chrome_app, None)
            assert selected is not None
        else:
            return None
        executable = chrome_executable(selected)
        assert executable is not None
        return executable

    async def _launch_hidden(self) -> Browser:
        assert self._playwright is not None
        root = paths().chrome_profiles
        root.mkdir(parents=True, exist_ok=True)
        self._profile = Path(tempfile.mkdtemp(prefix="hearth-", dir=root))
        (self._profile / "hearth-owner.json").write_text(
            json.dumps({"pid": os.getpid()}), encoding="utf-8"
        )
        app = await asyncio.to_thread(
            discover_chrome,
            self.settings.chrome_app,
            Path(self._playwright.chromium.executable_path),
        )
        if app is None:
            raise RuntimeError("Chrome not found; hearth needs it to read this page")
        args = hidden_launch_args(self._profile, self.settings, proxied=self._proxied)
        if app.suffix != ".app":
            try:
                # Use our existing hidden-reader arguments and profile; Playwright owns
                # the inherited pipe descriptors when it starts the executable itself.
                owned = await self._playwright.chromium.launch(
                    executable_path=str(app),
                    headless=False,
                    chromium_sandbox=self.settings.sandbox,
                    ignore_default_args=True,
                    args=[*args, *self._screen_args(), "--remote-debugging-pipe"],
                    env=self._screen_environment(),
                    timeout=15000,
                )
                await self._record_profile_process()
                return owned
            except BaseException:
                await finish_cleanup(self._stop_playwright())
                raise
        # Cancelling open(1) cannot withdraw a launch already sent to LaunchServices.
        # Keep the profile until cleanup can see the browser, even on a read timeout.
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 15
        await finish_cleanup(self._open_mac_app(app, args, deadline))
        while loop.time() < deadline:
            if endpoint := devtools_socket_url(self._profile):
                self._line = asyncio.create_task(open_line(endpoint))
                return await self._playwright.chromium.connect_over_cdp(endpoint, timeout=15000)
            await asyncio.sleep(0.02)
        raise TimeoutError("Chrome did not publish DevToolsActivePort within 15 seconds")

    async def _open_mac_app(self, app: Path, args: list[str], deadline: float) -> None:
        async with asyncio.timeout_at(deadline):
            await self._launch_app_bundle(app, args)
            while True:
                if process := await self._profile_process():
                    self._process = process
                    return
                await asyncio.sleep(0.05)

    @staticmethod
    async def _launch_app_bundle(app: Path, args: list[str]) -> None:
        # LaunchServices keeps the app hidden from its first window. open(1) only
        # forwards standard streams, not Chrome's DevTools pipe descriptors 3 and 4.
        proc = await asyncio.create_subprocess_exec(
            "/usr/bin/open",
            "-g",
            "-j",
            "-n",
            "-a",
            str(app),
            "--args",
            *args,
            "--remote-debugging-port=0",
            stderr=asyncio.subprocess.PIPE,
        )
        _, error = await proc.communicate()
        if proc.returncode:
            raise RuntimeError(f"Chrome launch failed: {error.decode().strip()}")

    async def _profile_process(self) -> psutil.Process | None:
        if self._profile is None:
            return None
        expected = self._profile.resolve()
        pattern = f"--user-data-dir=.*{re.escape(self._profile.name)}"
        for process in await asyncio.to_thread(matching, pattern, self._browser_names()):
            try:
                if await asyncio.to_thread(_process_profile, process) == expected:
                    return process
            except psutil.NoSuchProcess:
                continue  # The candidate exited after it was listed.
        return None

    async def _profile_pid(self) -> int | None:
        process = await self._profile_process()
        return process.pid if process is not None else None

    async def _record_profile_process(self) -> None:
        process = await self._profile_process()
        if process is None or (self._process is not None and process != self._process):
            raise RuntimeError("Chrome process ownership unavailable")
        self._process = process

    async def _terminate_owned(self) -> bool:
        assert self._profile is not None
        process = await self._profile_process()
        if process is None:
            return True
        if self._process is not None and process != self._process:
            log.error("Owned Chrome process changed; cannot verify process termination")
            return False
        self._process = process
        # Windows ends a browser's helper processes after the browser itself, and they hold
        # its profile files meanwhile.
        helpers = descendants(process.pid) if sys.platform == "win32" else ()
        try:
            # psutil checks the process creation time again before each signal.
            process.terminate()
            for _ in range(20):
                if not process.is_running():
                    _stop_helpers(helpers)
                    return True
                await asyncio.sleep(0.05)
            process.kill()
            for _ in range(20):
                if not process.is_running():
                    _stop_helpers(helpers)
                    return True
                await asyncio.sleep(0.05)
        except psutil.NoSuchProcess:
            _stop_helpers(helpers)
            return True
        log.error("Owned Chrome did not exit after termination")
        return False

    async def _context(self, proxy: ProxySettings | None = None) -> BrowserContext:
        if self._unsafe:
            raise RuntimeError("Previous browser cleanup could not be verified; restart Hearth")
        for attempt in range(2):
            if self._browser is None or not self._browser.is_connected():
                await self._close_browser()
                self._browser = await self._launch()
            try:
                return await self._browser.new_context(
                    viewport={
                        "width": self.settings.viewport_width,
                        "height": self.settings.viewport_height,
                    },
                    accept_downloads=False,
                    service_workers="block",
                    proxy=proxy,
                )
            except Error:
                if attempt or self._browser.is_connected():
                    raise
                log.warning("Chrome disconnected; relaunching once")
        raise RuntimeError("Unreachable browser recovery state")

    @asynccontextmanager
    async def operation(self) -> AsyncIterator[None]:
        """Hold the browser through an operation, including gaps between pages."""
        # Reference counts are event-loop local. Chrome can be starting or creating a
        # context under _lock without delaying unrelated HTTP-only requests.
        if self._idle_task:
            self._idle_task.cancel()
            self._idle_task = None
        self._active += 1
        try:
            yield
        finally:
            await finish_cleanup(self._release())

    async def _release(self) -> None:
        self._active -= 1
        if self._active:
            return
        if self.settings.idle_close_s:
            self._idle_task = asyncio.create_task(self._close_when_idle())
        else:
            async with self._lock:
                if not self._active:
                    await self._close_browser()

    @asynccontextmanager
    async def page(self, *, proxy: ProxySettings | None = None) -> AsyncIterator[Page]:
        async with self.operation(), AsyncExitStack() as stack:
            budget = current_budget.get()
            async with AsyncExitStack() as setup:
                with budget.reader_queue() if budget else nullcontext():
                    await stack.enter_async_context(self._slots)
                    await setup.enter_async_context(self._lock)
                    if budget:
                        budget.check_browser_start()
                context_ids = await self._context_ids()
                context = await self._context(proxy) if proxy is not None else await self._context()
                stack.push_async_callback(self._finish_context, context)
                created = await self._context_ids() - context_ids
            yield await self._new_page(context, created)

    async def _finish_context(self, context: BrowserContext) -> None:
        try:
            await finish_cleanup(self._close_context(context))
        except Error as exc:
            label = browser_error_label(exc)
            log.debug("Context already closed: %s", label)

    async def _context_ids(self) -> frozenset[str]:
        """Browser context IDs, used to address the context created under the manager lock."""
        if self._profile is None or self._browser is None or not self._browser.is_connected():
            return frozenset()
        session = await self._browser.new_browser_cdp_session()
        try:
            result = await session.send("Target.getBrowserContexts")
        finally:
            await session.detach()
        return frozenset(result.get("browserContextIds", []))

    async def _new_page(self, context: BrowserContext, created: frozenset[str]) -> Page:
        if self._profile is None or len(created) != 1:
            return await context.new_page()
        # Playwright's new_page raises a foreground window, which on macOS activates Chrome
        # and takes focus from the person's app. A background target opens its window
        # inactive, so the launched-hidden browser stays hidden while the page renders normally.
        browser = context.browser
        assert browser is not None
        line = self._line.result() if self._line and self._line.done() else None
        session = await browser.new_browser_cdp_session()
        try:
            async with context.expect_page(timeout=15000) as opened:
                target = await session.send(
                    "Target.createTarget",
                    {
                        "url": "about:blank",
                        "browserContextId": next(iter(created)),
                        "newWindow": True,
                        "background": True,
                    },
                )
            page = await opened.value
            if line is not None and line.is_open:
                reach(page, line, target["targetId"])
            return page
        finally:
            await session.detach()

    async def _close_context(self, context: BrowserContext) -> None:
        if not await _bounded_close(context.close(), "browser context"):
            await self.abort(context.browser)

    async def abort(self, owner: Browser | None = None) -> bool:
        """Stop the owned browser when a context cannot be closed safely."""
        async with self._lock:
            # A cancelled sibling can finish cleanup after another read launches Chrome.
            if owner is not None and owner is not self._browser:
                return not self._unsafe
            headless = self._profile is None
            stopped = await self._close_browser()
            if headless and self._playwright:
                stopped = await self._stop_playwright()
            self._unsafe = not stopped
            return stopped

    async def _close_when_idle(self) -> None:
        await asyncio.sleep(self.settings.idle_close_s)
        async with self._lock:
            # A newly arriving operation must not cancel teardown once it has started.
            self._idle_task = None
            if not self._active:
                await self._close_browser()

    async def _close_browser(self) -> bool:
        stopped = self._browser is None and self._profile is None and not self._unsafe
        await self._close_line()
        if self._browser:
            closed = False
            try:
                if self._browser.is_connected():
                    closed = await _bounded_close(self._close_over_cdp(), "Chrome")
            except Error as exc:
                label = browser_error_label(exc)
                log.debug("Chrome already closed: %s", label)
            if not closed and self._profile is None:
                try:
                    stopped = await _bounded_close(self._browser.close(), "headless Chrome")
                except Error as exc:
                    label = browser_error_label(exc)
                    log.debug("Headless Chrome already closed: %s", label)
                finally:
                    stopped = await self._stop_playwright() or stopped
            elif closed:
                stopped = True
            self._browser = None
        if self._profile is not None:
            stopped = await self._terminate_owned()
        if self._display is not None and stopped:
            display, self._display = self._display, None
            await asyncio.to_thread(display.stop)
        if self._profile and stopped and not self._keep_profile:
            await self._remove_profile(self._profile)
        if stopped:
            self._process = None
            self._profile = None
        self._unsafe = not stopped
        return stopped

    async def _close_line(self) -> None:
        opening, self._line = self._line, None
        if opening is not None:
            opening.cancel()  # without effect once it is open
            await asyncio.wait({opening})
            if not opening.cancelled() and (line := opening.result()) is not None:
                await line.close()

    async def _remove_profile(self, profile: Path) -> None:
        # Browser.close acknowledges before Chrome finishes flushing its profile. One that
        # stays in use is left; the next start removes it (`remove_dead_profiles`).
        for attempt in range(30):
            try:
                await asyncio.to_thread(remove_tree, profile)
                return
            except FileNotFoundError:
                return
            except OSError as exc:
                if exc.errno != errno.ENOTEMPTY or attempt == 29:
                    log.warning("Chrome profile cleanup failed: %s", type(exc).__name__)
                    return
                await asyncio.sleep(0.1)

    async def _close_over_cdp(self) -> None:
        assert self._browser is not None
        session = await self._browser.new_browser_cdp_session()
        await session.send("Browser.close")

    async def close(self) -> None:
        async with self._lock:
            if self._idle_task:
                self._idle_task.cancel()
                self._idle_task = None
            await self._shutdown()

    async def _shutdown(self) -> None:
        await self._close_browser()
        await self._stop_playwright()

    async def _stop_playwright(self) -> bool:
        if self._playwright:
            stopped = await _bounded_close(self._playwright.stop(), "Playwright driver")
            self._playwright = None
            return stopped
        return True
