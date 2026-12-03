"""Private Unix-socket daemon entry point."""

import argparse
import asyncio
import json
import logging
import os
import sys
import tempfile
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path

import uvicorn

from hearth.config import Settings
from hearth.daemon import shutdown_receipt
from hearth.daemon.app import create_app
from hearth.daemon.browser_shutdown import BrowserShutdown
from hearth.daemon.legacy_notice import LocalHTTP
from hearth.daemon.lifecycle import _startup_lock
from hearth.daemon.logging import configure_logging
from hearth.daemon.paths import paths
from hearth.daemon.sockets import bind_listener, inherited_listener, unlink_owned


@contextmanager
def private_state(home: Path) -> Iterator[None]:
    """Everything the daemon creates is owner-only: files 0600, directories 0700.

    An older home was created at the umask default (0755), so it is narrowed here; a umask
    of 077 for the daemon's lifetime covers the files and folders created beneath it (the
    PDF copies, the SQLite files, the logs). Restored on exit so an in-process caller, a test,
    keeps its own umask.
    """
    previous = os.umask(0o077)
    try:
        info = home.lstat() if home.exists() else None
        if info is not None and info.st_uid == os.getuid() and not home.is_symlink():
            home.chmod(0o700)
        yield
    finally:
        os.umask(previous)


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
        root = paths().chrome_profiles.resolve()
        with private_state(paths().home):
            root.mkdir(mode=0o700, parents=True, exist_ok=True)
            # Playwright chooses its own --user-data-dir beneath the driver's TMPDIR.
            with tempfile.TemporaryDirectory(prefix="hearthd-", dir=root) as directory:
                owner = Path(directory) / "hearth-owner.json"
                owner.write_text(json.dumps({"pid": os.getpid()}))
                os.environ["TMPDIR"] = directory
                asyncio.run(serve())
    except (RuntimeError, OSError, ValueError) as exc:
        logging.getLogger(__name__).error(
            {"operation": "startup", "status": "error", "reason": str(exc)}
        )
        sys.stderr.write(f"Daemon startup failed: {exc}\n")
        raise SystemExit(1) from None


if __name__ == "__main__":
    main(sys.argv[1:])
