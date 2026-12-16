"""The window of `hearth unlock`: an ordinary Chrome that hearth does not drive.

A site's check refuses a person in a browser that is under automation (tried 2026-11-17 on
a Cloudflare check: the person clicked and the check came back). So this window is not
under automation: no debugging port, no automation flag, nothing injected, nothing watched.
hearth starts Chrome on a profile of its own with the page's address, waits until the
person closes the window, and only then opens that profile to read the cookies the site
set. The reader that later carries those cookies still says it is automated.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

from playwright.async_api import async_playwright

from hearth.config import BrowserSettings, paths
from hearth.engine.browser.chrome import chrome_executable, discover_chrome
from hearth.engine.browser.passes import CHECK_COOKIES
from hearth.system import desktop

log = logging.getLogger(__name__)
Outcome = Literal["passed", "closed", "timeout"]
_POLL_S = 1.0
# Two polls without a window: a window being moved between screens can vanish for one.
_GONE_POLLS = 2
_QUIT_GRACE_S = 8.0
# Arguments of an ordinary launch. The profile is hearth's own and thrown away afterwards;
# the mock keychain (macOS) and the basic store (Linux) keep Chrome from asking for the login
# keychain or keyring and let the same profile be opened again below. None of them is visible
# to a page.
_ARGS = (
    "--no-first-run",
    "--no-default-browser-check",
    "--use-mock-keychain",
    "--password-store=basic",
    "--new-window",
)
# The instance's real windows, wherever they are: minimized or on another desktop still
# counts, a helper window a few points across does not.
_WINDOWS = """ObjC.import('CoreGraphics');
function run(argv) {
    const pid = parseInt(argv[0]);
    const all = ObjC.deepUnwrap(ObjC.castRefToObject($.CGWindowListCopyWindowInfo(0, 0)));
    return String(all.filter(w => w.kCGWindowOwnerPID === pid && w.kCGWindowLayer === 0
        && w.kCGWindowBounds.Width >= 200 && w.kCGWindowBounds.Height >= 200).length);
}"""


# The quit a person's Cmd-Q sends. Measured 2026-11-17: after SIGTERM the profile's cookie
# database was empty; after this it held the cookie the page had set four seconds before.
_QUIT = """ObjC.import('AppKit');
function run(argv) {
    const app = $.NSRunningApplication.runningApplicationWithProcessIdentifier(parseInt(argv[0]));
    return String(!app.isNil() && app.terminate);
}"""


def quit_app(pid: int) -> None:
    if sys.platform != "darwin":
        # Chrome then exits at once, so cookies of its last 30 s can be lost: no other signal
        # asks for more. A clearance cookie that ended the wait is on disk already, and a
        # person who closes the window ends Chrome the ordinary way.
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGTERM)
        return
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        subprocess.run(  # noqa: S603 - fixed program and script, a process ID
            ["/usr/bin/osascript", "-l", "JavaScript", "-e", _QUIT, str(pid)],
            capture_output=True,
            check=False,
            timeout=10,
        )


def check_cookie_on_disk(profile: Path) -> bool:
    """Whether the profile's cookie database holds a check vendor's clearance cookie.

    Only names are read (they are not encrypted), from a copy, while Chrome runs. Chrome
    writes its cookies every 30 s, so this turns true some seconds after the check passed.
    """
    database = profile / "Default" / "Cookies"
    if not database.exists():
        return False
    try:
        with tempfile.TemporaryDirectory() as folder:
            copy = Path(folder) / "Cookies"
            shutil.copy(database, copy)
            for suffix in ("-wal", "-journal"):
                extra = Path(f"{database}{suffix}")
                if extra.exists():
                    shutil.copy(extra, f"{copy}{suffix}")
            connection = sqlite3.connect(copy)
            try:
                names = {row[0] for row in connection.execute("select name from cookies")}
            finally:
                connection.close()
    except (OSError, sqlite3.Error):
        return False
    return bool(names & CHECK_COOKIES)


def chrome_binary(settings: BrowserSettings) -> Path:
    """Google Chrome's executable; the unlock window is the browser a person would use."""
    app = discover_chrome(settings.chrome_app, None)
    binary = chrome_executable(app) if app is not None else None
    if binary is None:
        raise RuntimeError("hearth unlock needs Google Chrome; it was not found")
    return binary


def count_windows(pid: int) -> int | None:
    """How many windows the instance has, or None when the system would not say."""
    if sys.platform != "darwin":
        return None  # Chrome on Linux exits with its last window; `wait_done` sees that.
    try:
        done = subprocess.run(  # noqa: S603 - fixed program and script, a process ID
            ["/usr/bin/osascript", "-l", "JavaScript", "-e", _WINDOWS, str(pid)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
            timeout=10,
        )
        return int(done.stdout.strip())
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


class PlainWindow:
    def __init__(
        self,
        process: asyncio.subprocess.Process,
        profile: Path,
        binary: Path,
        *,
        sandbox: bool = True,
        windows: Callable[[int], int | None] = count_windows,
        passed: Callable[[Path], bool] = check_cookie_on_disk,
    ) -> None:
        self._process, self.profile, self._binary = process, profile, binary
        self._sandbox, self._windows, self._passed = sandbox, windows, passed

    async def wait_done(
        self, timeout_s: float, clock: Callable[[], float] = time.monotonic
    ) -> Outcome:
        """Until a check vendor's clearance cookie is on disk, the person closes the window
        or quits that Chrome, or time runs out."""
        deadline = clock() + timeout_s
        seen, gone = False, 0
        while clock() < deadline:
            if self._process.returncode is not None:
                return "closed"
            if await asyncio.to_thread(self._passed, self.profile):
                return "passed"
            count = await asyncio.to_thread(self._windows, self._process.pid)
            if count:
                seen, gone = True, 0
            elif seen and count == 0:
                gone += 1
                if gone >= _GONE_POLLS:
                    return "closed"
            await asyncio.sleep(_POLL_S)
        return "timeout"

    async def quit(self) -> None:
        """End the instance the way a person's quit does, so its cookies reach the disk."""
        if self._process.returncode is not None:
            return
        await asyncio.to_thread(quit_app, self._process.pid)
        try:
            await asyncio.wait_for(self._process.wait(), _QUIT_GRACE_S)
        except TimeoutError:
            # It did not quit (a dialog, a hung page): the cookies of this try are lost.
            log.warning("The unlock window did not quit; ending it")
            with contextlib.suppress(ProcessLookupError):
                self._process.kill()
            await self._process.wait()

    async def cookies(self) -> list[dict[str, Any]]:
        """The cookies the window's profile holds, read once the window is gone.

        The profile is opened headless, with no page loaded, only to list its cookies.
        """
        await self.quit()
        async with async_playwright() as playwright:
            context = await playwright.chromium.launch_persistent_context(
                str(self.profile),
                executable_path=str(self._binary),
                headless=True,
                chromium_sandbox=self._sandbox,
                args=["--use-mock-keychain", "--no-first-run"],
            )
            try:
                return [dict(cookie) for cookie in await context.cookies()]
            finally:
                await context.close()


@asynccontextmanager
async def plain_window(
    url: str, settings: BrowserSettings | None = None
) -> AsyncGenerator[PlainWindow]:
    """An ordinary Chrome window on ``url``; the instance and its profile end on exit."""
    settings = settings or BrowserSettings()
    binary = chrome_binary(settings)
    root = paths().home / "unlock"
    root.mkdir(parents=True, exist_ok=True)
    profile = Path(tempfile.mkdtemp(prefix="profile-", dir=root))
    process = await asyncio.create_subprocess_exec(
        str(binary),
        f"--user-data-dir={profile}",
        *_ARGS,
        *(() if settings.sandbox else ("--no-sandbox",)),
        url,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
        # The daemon can have been started without the variables that name the desktop.
        env=await asyncio.to_thread(desktop.session_environment)
        if sys.platform == "linux"
        else None,
    )
    window = PlainWindow(process, profile, binary, sandbox=settings.sandbox)
    try:
        yield window
    finally:
        await window.quit()
        # The profile holds the site's cookies: it does not outlive the unlock.
        await asyncio.to_thread(shutil.rmtree, profile, True)
