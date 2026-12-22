"""Entry point of the private local daemon."""

import argparse
import asyncio
import json
import logging
import os
import sys
import tempfile
import time
from collections.abc import Iterator, Sequence
from contextlib import AsyncExitStack, ExitStack, contextmanager, suppress
from pathlib import Path

import psutil
import uvicorn

from hearth.config import Settings
from hearth.config.daemon_paths import paths, uses_loopback
from hearth.config.private_files import private_directory
from hearth.daemon import loopback, shutdown_receipt, sockets
from hearth.daemon.app import create_app
from hearth.daemon.browser_shutdown import BrowserShutdown
from hearth.daemon.legacy_notice import LocalHTTP
from hearth.daemon.lifecycle import _startup_lock
from hearth.daemon.logging import configure_logging
from hearth.daemon.orphan_start import Pending
from hearth.daemon.sockets import Binding, bind_listener, inherited_listener
from hearth.daemon.token_guard import TokenGuard
from hearth.system.files import TEMP_VARIABLES, USER_TEMP

_CLAIM_S = 5
# How long a worker thread may keep the interpreter while the event loop waits for it.
# Python's 5 ms is paid at every hand-over: beside four pages being turned into text a
# 280 KB local download took 797 ms at the median, 48 ms at 0.2 ms and 9 ms with no page,
# with as many pages done (2026-12-21).
_TURN_S = 0.0002


def prepare_home(home: Path) -> None:
    """A home that hearth creates is 0700; an existing one, and the umask, are left alone."""
    private_directory(home)


async def serve(*, process_lifetime: bool = False) -> None:
    with ExitStack() as files:
        if uses_loopback():
            owner, own = await _own_loopback(files)
            if process_lifetime:
                os.dup(owner)
            await _serve_listener(own)
            return
        binding = inherited_listener()
        if binding is not None:
            inherited = os.environ.pop("HEARTH_OWNER_FDS", None)
            if inherited is None:
                binding.listener.close()
                raise RuntimeError("Package changed during startup; retry the request")
            owners = tuple(int(fd) for fd in inherited.split(","))
            for fd in owners:
                os.set_inheritable(fd, False)
                files.callback(os.close, fd)
            if not os.path.samestat(os.fstat(owners[0]), paths().lock.with_suffix(".owner").stat()):
                raise RuntimeError("Daemon started with a different home lock")
        else:
            async with _startup_lock():
                owner = files.enter_context(sockets.claim_home())
                with sockets.legacy_start_locks() as foreign:
                    if await asyncio.to_thread(sockets.previous_process_alive):
                        raise sockets.HomeOccupied("A previous daemon is still using this home")
                    binding = bind_listener()
                    owners = (owner, *(os.dup(fd) for fd in foreign))
                    for fd in owners[1:]:
                        files.callback(os.close, fd)
        if process_lifetime:
            # Keep a non-inheritable copy until the kernel releases it at process exit.
            for fd in owners:
                os.dup(fd)
        await _serve_listener(binding)


async def _own_loopback(files: ExitStack) -> tuple[int, Binding]:
    start = os.environ.pop(loopback.START_ID, None)
    async with AsyncExitStack() as starting:
        if start is None:
            await starting.enter_async_context(_startup_lock())
        # else the launcher holds the startup lock until this daemon answers.
        deadline = time.monotonic() + _CLAIM_S
        while True:
            try:
                owner = files.enter_context(sockets.claim_home())
                break
            except sockets.HomeOccupied:
                # A client that asks whether a daemon runs holds the lock for that moment.
                if time.monotonic() >= deadline:
                    raise
                await asyncio.sleep(0.02)
        return owner, sockets.bind_loopback(start or Pending().start)


async def _watch_listener(binding: Binding, server: uvicorn.Server) -> None:
    path = paths().socket
    while not server.should_exit:
        try:
            # On Windows asyncio closes the listening socket after one failed accept.
            lost = binding.listener.fileno() == -1 or not await asyncio.to_thread(
                sockets.still_serving, path, binding.identity
            )
        except (OSError, psutil.Error) as exc:
            logging.getLogger(__name__).debug("Listener ownership unknown: %s", type(exc).__name__)
            lost = False
        if lost:
            logging.getLogger(__name__).warning({"operation": "shutdown", "reason": "socket lost"})
            server.should_exit = True
            if binding.endpoint is not None:
                await asyncio.to_thread(loopback.close, path, binding.endpoint)
            return
        await asyncio.sleep(0.5)


async def _serve_listener(binding: Binding) -> None:
    layout = paths()
    settings = await asyncio.to_thread(Settings)
    server: uvicorn.Server | None = None

    def shutdown() -> None:
        if server:
            server.should_exit = True
        if binding.endpoint is not None:
            loopback.close(layout.socket, binding.endpoint)

    browsers = BrowserShutdown(layout.chrome_profiles, settings.browser.chrome_app)
    with shutdown_receipt.publish(layout.lock.with_suffix(".shutdown"), binding.identity):
        try:
            app = create_app(settings, shutdown)
            browsers.watch(app)
            config = uvicorn.Config(
                TokenGuard(app, binding.endpoint.token) if binding.endpoint else app,
                http=LocalHTTP,
                log_config=None,
                access_log=False,
                timeout_graceful_shutdown=10,
            )
            server = uvicorn.Server(config)
            watcher = asyncio.create_task(_watch_listener(binding, server))
            try:
                await server.serve(sockets=[binding.listener])
            finally:
                watcher.cancel()
                await asyncio.gather(watcher, return_exceptions=True)
        finally:
            binding.listener.close()
            # The browser may outlive the driver. Verify its exit before acknowledging stop.
            await asyncio.to_thread(browsers.finish)
            if binding.endpoint is not None:
                # The home's lock keeps every successor out until this process is gone, and
                # a launcher that waits for this start holds the startup lock.
                sockets.release_listener(binding.identity)
            else:
                async with _startup_lock():
                    sockets.release_listener(binding.identity)


@contextmanager
def _temporary_folder(root: Path) -> Iterator[Path]:
    """Playwright chooses its own --user-data-dir beneath the driver's temporary folder."""
    record = json.dumps({"pid": os.getpid()})
    owner: Path | None = None
    try:
        with tempfile.TemporaryDirectory(
            prefix="hearthd-", dir=root, ignore_cleanup_errors=sys.platform == "win32"
        ) as directory:
            owner = Path(directory) / "hearth-owner.json"
            owner.write_text(record, encoding="utf-8")
            yield owner.parent
    finally:
        if sys.platform == "win32" and owner is not None and owner.parent.is_dir():
            # Windows kept what was still open. The next start finds the folder by this file.
            with suppress(OSError):
                owner.write_text(record, encoding="utf-8")


@contextmanager
def _short_turns() -> Iterator[None]:
    """Threads hand the interpreter over quickly; an in-process caller's setting comes back."""
    before = sys.getswitchinterval()
    sys.setswitchinterval(_TURN_S)
    try:
        yield
    finally:
        sys.setswitchinterval(before)


def main(argv: Sequence[str] = ()) -> None:
    # Arguments come only from the entry point below: an in-process caller (a test) must
    # not have its own command line parsed as the daemon's.
    parser = argparse.ArgumentParser(prog="python -m hearth.daemon")
    parser.add_argument("--home", type=Path)
    args = parser.parse_args(list(argv))
    if args.home is not None:
        os.environ["HEARTH_HOME"] = str(args.home)
    try:
        settings = Settings()
    except (ValueError, OSError) as exc:
        sys.stderr.write(f"Invalid hearth config: {exc}\n")
        raise SystemExit(1) from None
    configure_logging(paths().log_file, settings.daemon)
    try:
        prepare_home(paths().home)
        root = private_directory(paths().chrome_profiles.resolve())
        with _temporary_folder(root) as directory, _short_turns():
            os.environ[USER_TEMP] = next(filter(None, map(os.environ.get, TEMP_VARIABLES)), "")
            for name in TEMP_VARIABLES:
                os.environ[name] = str(directory)
            asyncio.run(serve(process_lifetime=True))
    except (RuntimeError, OSError, ValueError) as exc:
        logging.getLogger(__name__).error(
            {"operation": "startup", "status": "error", "reason": type(exc).__name__}
        )
        sys.stderr.write(f"Daemon startup failed: {exc}\n")
        raise SystemExit(1) from None


if __name__ == "__main__":
    main(sys.argv[1:])
