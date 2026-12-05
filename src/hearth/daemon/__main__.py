"""Private Unix-socket daemon entry point."""

import argparse
import asyncio
import json
import logging
import os
import sys
import tempfile
from collections.abc import Sequence
from contextlib import ExitStack
from pathlib import Path

import psutil
import uvicorn

from hearth.config import Settings
from hearth.config.daemon_paths import paths
from hearth.config.private_files import private_directory
from hearth.daemon import shutdown_receipt, sockets
from hearth.daemon.app import create_app
from hearth.daemon.browser_shutdown import BrowserShutdown
from hearth.daemon.legacy_notice import LocalHTTP
from hearth.daemon.lifecycle import _startup_lock
from hearth.daemon.logging import configure_logging
from hearth.daemon.sockets import Binding, bind_listener, inherited_listener


def prepare_home(home: Path) -> None:
    """A home that hearth creates is 0700; an existing one, and the umask, are left alone."""
    private_directory(home)


async def serve(*, process_lifetime: bool = False) -> None:
    with ExitStack() as files:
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


async def _watch_listener(binding: Binding, server: uvicorn.Server) -> None:
    path = paths().socket
    while not server.should_exit:
        try:
            lost = not await asyncio.to_thread(sockets.still_serving, path, binding.identity)
        except (OSError, psutil.Error) as exc:
            logging.getLogger(__name__).debug("Listener ownership unknown: %s", type(exc).__name__)
            lost = False
        if lost:
            logging.getLogger(__name__).warning({"operation": "shutdown", "reason": "socket lost"})
            server.should_exit = True
            return
        await asyncio.sleep(0.5)


async def _serve_listener(binding: Binding) -> None:
    layout = paths()
    settings = await asyncio.to_thread(Settings)
    server: uvicorn.Server | None = None

    def shutdown() -> None:
        if server:
            server.should_exit = True

    browsers = BrowserShutdown(layout.chrome_profiles, settings.browser.chrome_app)
    with shutdown_receipt.publish(layout.lock.with_suffix(".shutdown"), binding.identity):
        try:
            app = create_app(settings, shutdown)
            browsers.watch(app)
            config = uvicorn.Config(
                app, http=LocalHTTP, log_config=None, access_log=False, timeout_graceful_shutdown=10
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
            async with _startup_lock():
                sockets.release_listener(binding.identity)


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
        # Playwright chooses its own --user-data-dir beneath the driver's TMPDIR.
        with tempfile.TemporaryDirectory(prefix="hearthd-", dir=root) as directory:
            (Path(directory) / "hearth-owner.json").write_text(json.dumps({"pid": os.getpid()}))
            os.environ["TMPDIR"] = directory
            asyncio.run(serve(process_lifetime=True))
    except (RuntimeError, OSError, ValueError) as exc:
        logging.getLogger(__name__).error(
            {"operation": "startup", "status": "error", "reason": type(exc).__name__}
        )
        sys.stderr.write(f"Daemon startup failed: {exc}\n")
        raise SystemExit(1) from None


if __name__ == "__main__":
    main(sys.argv[1:])
