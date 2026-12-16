"""Unlocks an agent asks for: the daemon opens the window and alerts the person.

An agent cannot pass a site's check, and a terminal command it can only relay left research
stalled (2026-12-10). The `unlock` tool opens the same ordinary Chrome window as
`hearth unlock` (unlock/plain_window.py), which hearth does not drive, posts a notification,
and keeps the window open across the agent's calls: each call waits a bounded time, the window
up to `unlock.timeout_s` (docs/DESIGN.md section 5, Unlock and passes).
"""

from __future__ import annotations

import asyncio
import logging
import subprocess
import sys
import time
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager, ExitStack
from dataclasses import dataclass
from typing import TYPE_CHECKING

from hearth.engine.browser.passes import Pass, PassStore, site_cookies
from hearth.system import desktop
from hearth.unlock.session import Outcome, Window, display_problem, single_unlock

if TYPE_CHECKING:
    from hearth.config import Settings
    from hearth.policy.gate import PolicyGate

log = logging.getLogger(__name__)
type WindowFactory = Callable[[str, Settings], AbstractAsyncContextManager[Window]]
# A result nobody collected is stale after this long; the next call reads the page afresh.
_RESULT_KEPT_S = 600.0
# The site goes in as an argument, never into the script text.
_NOTIFY = """function run(argv) {
    const app = Application.currentApplication();
    app.includeStandardAdditions = true;
    app.displayNotification(argv[1], {withTitle: argv[0], soundName: 'Glass'});
}"""


@dataclass(frozen=True)
class Finished:
    """How the window ended and what it left. ``made`` is the pass stored from it."""

    site: str
    at: float
    outcome: Outcome | None = None
    made: Pass | None = None
    error: str | None = None


@dataclass(frozen=True)
class Job:
    url: str
    site: str
    started: float
    timeout_s: float
    notified: bool
    task: asyncio.Task[Finished]


def notify(site: str) -> None:
    """Ask the person to look, with a sound. A failure is logged; the window still opens."""
    message = f"{site} shows a check only you can pass. It is open in a Chrome window."
    try:
        if sys.platform == "linux":
            desktop.notify("hearth", message)
            return
        subprocess.run(  # noqa: S603 - fixed program and script; the text is an argument
            ["/usr/bin/osascript", "-l", "JavaScript", "-e", _NOTIFY, "hearth", message],
            capture_output=True,
            check=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("The unlock notification was not shown: %s", type(exc).__name__)


def _plain_window(url: str, settings: Settings) -> AbstractAsyncContextManager[Window]:
    # Playwright loads only when a window opens.
    from hearth.unlock.plain_window import plain_window  # noqa: PLC0415

    return plain_window(url, settings.browser)


class Unlocks:
    """The daemon's one agent unlock at a time, and its result until a call collects it."""

    def __init__(
        self,
        gate: PolicyGate,
        *,
        store: PassStore | None = None,
        window: WindowFactory = _plain_window,
        notify: Callable[[str], None] = notify,
        display: Callable[[Settings], str | None] = display_problem,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.gate = gate
        self.store = store or PassStore()
        self.clock = clock
        self._window, self._notify, self._display = window, notify, display
        self._job: Job | None = None

    @property
    def running(self) -> bool:
        return self._job is not None and not self._job.task.done()

    def current(self, site: str) -> Job | None:
        """This site's open window, or its result that no call has collected yet."""
        job = self._job
        if job is None or job.site != site:
            return None
        stale = (
            job.task.done()
            and not job.task.cancelled()
            and self.clock() - job.task.result().at > _RESULT_KEPT_S
        )
        return None if stale else job

    def other(self, site: str) -> Job | None:
        """A window open for another site: one person, one window at a time."""
        job = self._job
        return job if job is not None and job.site != site and not job.task.done() else None

    async def start(self, url: str, site: str) -> Job | str:
        """Open the window on ``url``, or say why it cannot open here."""
        settings = self.gate.settings
        if problem := await asyncio.to_thread(self._display, settings):
            return problem
        held = ExitStack()
        if not held.enter_context(single_unlock()):
            held.close()
            return "Refused: another hearth unlock is in progress; it has to finish first."
        timeout_s = settings.unlock.timeout_s
        task = asyncio.create_task(
            self._run(url, site, timeout_s, settings.unlock.notify, held), name="unlock"
        )
        job = Job(url, site, self.clock(), timeout_s, settings.unlock.notify, task)
        self._job = job
        return job

    async def wait(self, job: Job, seconds: float) -> Finished | None:
        """The window's result, or None while it is still open after ``seconds``."""
        # asyncio.wait leaves the window open when this call ends or is cancelled.
        await asyncio.wait({job.task}, timeout=max(seconds, 0.0))
        if not job.task.done():
            return None
        if job.task.cancelled():
            return Finished(job.site, self.clock(), error="the daemon closed the window")
        return job.task.result()

    def collected(self, job: Job) -> None:
        if self._job is job:
            self._job = None

    async def close(self) -> None:
        job, self._job = self._job, None
        if job is not None and not job.task.done():
            job.task.cancel()
            await asyncio.gather(job.task, return_exceptions=True)

    async def _run(
        self, url: str, site: str, timeout_s: float, alert: bool, held: ExitStack
    ) -> Finished:
        with held:
            try:
                async with self._window(url, self.gate.settings) as window:
                    if alert:
                        await asyncio.to_thread(self._notify, site)
                    outcome = await window.wait_done(timeout_s)
                    cookies = await window.cookies()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # A background failure must reach the next call (Chrome missing, a profile
                # that would not open), not end silently with the task.
                log.exception("The unlock window for %s failed", site)
                return Finished(site, self.clock(), error=f"{type(exc).__name__}: {exc}")
        kept = site_cookies(cookies, (site,), time.time())
        if not kept:
            return Finished(site, self.clock(), outcome)
        made = await asyncio.to_thread(self.store.save, site, (), kept)
        return Finished(site, self.clock(), outcome, made)
