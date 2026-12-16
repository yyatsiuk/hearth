"""Disposable background Chrome using the normal owned-process cleanup."""

import asyncio
import json
import logging
import os
import re
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from dataclasses import dataclass
from pathlib import Path

import psutil
from playwright.async_api import async_playwright

from hearth.cleanup import finish_cleanup
from hearth.config import BrowserSettings, Settings, paths
from hearth.engine.browser.chrome import chrome_executable, discover_chrome
from hearth.engine.browser.driver import (
    ChromeManager,
    devtools_socket_url,
    hidden_launch_args,
)
from hearth.engine.challenge.cdp import CDP
from hearth.engine.challenge.profiles import (
    ProfileLease,
    acquire_profile,
    lock_profile,
    profile_key,
    reusable_profile,
)
from hearth.system.processes import is_running
from hearth.system.spawn import NO_WINDOW

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class RecoveryBrowser:
    cdp: CDP
    endpoint: str
    profile: Path
    target_id: str
    session_id: str
    lease: ProfileLease | None = None

    def retain_profile(self) -> None:
        if self.lease is not None:
            self.lease.accepted = True


class _OwnedLaunch(ChromeManager):
    """Reuse Hearth's profile/PID-verified shutdown without attaching Playwright."""

    async def start(
        self, profile: Path, proxy_server: str, conceal_automation: bool, account_url: str
    ) -> None:
        self._profile = profile
        (profile / "hearth-owner.json").write_text(
            json.dumps({"pid": os.getpid()}), encoding="utf-8"
        )
        # Account sign-in is disabled; any startup account-service call goes to our
        # owned local rejection endpoint, never a public account service.
        (profile / "Default").mkdir(exist_ok=True)
        (profile / "Default" / "Preferences").write_text(
            json.dumps(
                {
                    "signin": {"allowed": False, "allowed_on_next_startup": False},
                }
            ),
            encoding="utf-8",
        )
        app = await _chrome_app(self.settings)
        args = [
            *hidden_launch_args(profile, self.settings, proxied=True),
            # The guard and the later Playwright capture attach independently; the
            # latter's connect_over_cdp accepts a WebSocket URL, not an inherited pipe.
            "--remote-debugging-port=0",
            f"--proxy-server={proxy_server}",
            f"--proxy-bypass-list=<-loopback>;{account_url.removeprefix('http://')}",
            f"--gaia-url={account_url}/",
            "--disable-sync",
            "--disable-component-update",
            "--disable-default-apps",
            # Host admission at CONNECT cannot see HTTP/2 origin coalescing inside TLS.
            "--disable-http2",
        ]
        if conceal_automation:
            args.remove("--enable-automation")
            args.append("--disable-blink-features=AutomationControlled")
        windowed = await self._has_screen()
        if windowed and app.suffix == ".app":
            launcher = await asyncio.create_subprocess_exec(
                "/usr/bin/open", "-g", "-j", "-n", "-a", str(app), "--args", *args
            )
            if await launcher.wait():
                raise RuntimeError("Background Chrome launch failed")
        else:
            executable = chrome_executable(app)
            assert executable is not None
            proc = await asyncio.create_subprocess_exec(
                executable,
                *(self._screen_args() or ["--headless"]),
                *args,
                env=self._screen_environment(),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                creationflags=NO_WINDOW,
            )
            self._process = psutil.Process(proc.pid)
        async with asyncio.timeout(15):
            while True:
                if endpoint := devtools_socket_url(profile):
                    await self._record_profile_process()
                    self.endpoint = endpoint
                    return
                await asyncio.sleep(0.04)


async def _chrome_app(settings: BrowserSettings) -> Path:
    app = discover_chrome(settings.chrome_app, None)
    if app is None:
        async with async_playwright() as playwright:
            app = discover_chrome(None, Path(playwright.chromium.executable_path))
    if app is None:
        raise RuntimeError("Chrome not found for browser recovery")
    return app


async def persistent_key(host: str, route: str, settings: BrowserSettings) -> str:
    executable = chrome_executable(await _chrome_app(settings))
    assert executable is not None
    # Any installed binary change starts fresh, including a Chrome version upgrade.
    identity = f"{executable.resolve()}:{executable.stat().st_mtime_ns}:{settings.mode}"
    return profile_key(host, route, identity)


async def _prepare_profile(manager: _OwnedLaunch, lease: ProfileLease) -> None:
    manager._profile = lease.path
    manager._keep_profile = lease.kept
    if lease.kept:
        if not await manager._terminate_owned():
            raise RuntimeError("Previous recovery Chrome could not be stopped")
        manager._process = None  # A later launch must not inherit the orphan's process identity.
        await asyncio.to_thread(lease.prepare)


async def _close_owned(manager: _OwnedLaunch, lease: ProfileLease) -> None:
    if lease.kept and lease.accepted:
        # Browser.close has already been sent; allow Chrome to flush its cookie DB.
        pid = await manager._profile_pid()
        for _ in range(50):
            if pid is None or not is_running(pid):
                break
            await asyncio.sleep(0.1)
    await manager.close()
    if manager._unsafe:
        raise RuntimeError("Recovery Chrome cleanup could not be verified")
    await asyncio.to_thread(lease.finish)


async def reset_profiles(*, expired_only: bool = False) -> tuple[int, int]:
    """Delete idle profiles after verified shutdown; optionally only unusable state."""
    deleted = busy = 0
    root = paths().chrome_profiles.resolve()
    for path in root.glob("hearth-keep-*"):
        if path.is_symlink() or not re.fullmatch(r"hearth-keep-[a-f0-9]{64}", path.name):
            continue
        if not path.is_dir():
            continue
        if expired_only and reusable_profile(path):
            continue
        with lock_profile(path.with_suffix(".lock")) as lock:
            if lock is None:
                busy += 1
                continue
            if expired_only and reusable_profile(path):
                continue
            manager = _OwnedLaunch()
            manager._profile, manager._keep_profile = path, True
            if not await manager._terminate_owned():
                busy += 1
                continue
            if await asyncio.to_thread(ProfileLease(path, "warm", lock).discard):
                deleted += 1
            else:
                busy += 1
    return deleted, busy


async def reject_account_request(
    _reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> None:
    try:
        writer.write(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        async with asyncio.timeout(2):
            await writer.drain()
    except (OSError, TimeoutError):
        pass  # The endpoint only rejects Chrome's optional startup request.
    finally:
        writer.close()
        with suppress(OSError):
            await writer.wait_closed()


@asynccontextmanager
async def open_recovery_browser(
    proxy: dict[str, str],
    *,
    conceal_automation: bool = True,
    settings: BrowserSettings | None = None,
    profile_key: str | None = None,
) -> AsyncIterator[RecoveryBrowser]:
    server = proxy.get("server", "")
    if not re.fullmatch(r"http://127\.0\.0\.1:[0-9]+", server) or not (
        0 < int(server.rsplit(":", 1)[1]) <= 65535
    ):
        raise ValueError("Browser recovery requires Hearth's loopback HTTP relay")
    manager = _OwnedLaunch(settings or Settings().browser)
    cdp = CDP()
    root = paths().chrome_profiles.resolve()
    root.mkdir(parents=True, exist_ok=True)
    if profile_key is not None:
        await finish_cleanup(reset_profiles(expired_only=True))
    async with AsyncExitStack() as stack:
        lease = stack.enter_context(acquire_profile(root, profile_key))
        accounts = await stack.enter_async_context(
            await asyncio.start_server(reject_account_request, "127.0.0.1", 0)
        )
        account_url = f"http://127.0.0.1:{accounts.sockets[0].getsockname()[1]}"
        stack.push_async_callback(lambda: finish_cleanup(_close_owned(manager, lease)))
        await finish_cleanup(_prepare_profile(manager, lease))
        await finish_cleanup(manager.start(lease.path, server, conceal_automation, account_url))
        stack.push_async_callback(lambda: finish_cleanup(cdp.close()))
        await finish_cleanup(cdp.open(manager.endpoint))
        async with asyncio.timeout(10):
            # A background target opens its own inactive window, like the production reader.
            target = await cdp.send(
                "Target.createTarget", {"url": "about:blank", "newWindow": True, "background": True}
            )
            target_id = target["targetId"]
            attach = await cdp.send(
                "Target.attachToTarget", {"targetId": target_id, "flatten": True}
            )
        yield RecoveryBrowser(
            cdp, manager.endpoint, lease.path, target_id, attach["sessionId"], lease
        )
