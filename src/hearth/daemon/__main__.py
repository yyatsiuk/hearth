"""Private Unix-socket daemon entry point."""

import argparse
import asyncio
import json
import logging
import os
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path

import uvicorn

from hearth.config import Settings
from hearth.config.daemon_paths import paths
from hearth.config.private_files import private_directory
from hearth.daemon import shutdown_receipt
from hearth.daemon.app import create_app
from hearth.daemon.browser_shutdown import BrowserShutdown
from hearth.daemon.legacy_notice import LocalHTTP
from hearth.daemon.lifecycle import _startup_lock
from hearth.daemon.logging import configure_logging
from hearth.daemon.sockets import bind_listener, inherited_listener, unlink_owned


def prepare_home(home: Path) -> None:
    """A home that hearth creates is 0700; an existing one, and the umask, are left alone."""
    private_directory(home)


async def serve() -> None:
    layout = paths()
    settings = await asyncio.to_thread(Settings)
    server: uvicorn.Server | None = None

    def shutdown() -> None:
        if server:
            server.should_exit = True

    binding = inherited_listener()
    if binding is None:
        async with _startup_lock():
            binding = await asyncio.to_thread(bind_listener)
    browsers = BrowserShutdown(layout.chrome_profiles, settings.browser.chrome_app)
    with shutdown_receipt.publish(layout.lock.with_suffix(".shutdown"), binding.identity):
        try:
            app = create_app(settings, shutdown)
            browsers.watch(app)
            config = uvicorn.Config(
                app, http=LocalHTTP, log_config=None, access_log=False, timeout_graceful_shutdown=10
            )
            server = uvicorn.Server(config)
            await server.serve(sockets=[binding.listener])
        finally:
            binding.listener.close()
            # The browser may outlive the driver. Verify its exit before acknowledging stop.
            await asyncio.to_thread(browsers.finish)
            async with _startup_lock():
                await asyncio.to_thread(unlink_owned, layout.socket, binding.identity)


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
            asyncio.run(serve())
    except (RuntimeError, OSError, ValueError) as exc:
        logging.getLogger(__name__).error(
            {"operation": "startup", "status": "error", "reason": type(exc).__name__}
        )
        sys.stderr.write(f"Daemon startup failed: {exc}\n")
        raise SystemExit(1) from None


if __name__ == "__main__":
    main(sys.argv[1:])
