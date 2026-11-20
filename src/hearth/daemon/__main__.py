"""Private Unix-socket daemon entry point."""

import asyncio
import logging
import sys

import uvicorn

from hearth.config import Settings
from hearth.daemon.app import create_app
from hearth.daemon.lifecycle import _startup_lock
from hearth.daemon.logging import configure_logging
from hearth.daemon.paths import paths
from hearth.daemon.sockets import bind_listener, inherited_listener, unlink_owned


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
    try:
        app = create_app(settings, shutdown)
        config = uvicorn.Config(
            app, log_config=None, access_log=False, timeout_graceful_shutdown=10
        )
        server = uvicorn.Server(config)
        await server.serve(sockets=[binding.listener])
    finally:
        binding.listener.close()
        async with _startup_lock():
            await asyncio.to_thread(unlink_owned, layout.socket, binding.identity)


def main() -> None:
    try:
        settings = Settings()
    except (ValueError, OSError) as exc:
        sys.stderr.write(f"Invalid hearth config: {exc}\n")
        raise SystemExit(1) from None
    configure_logging(paths().log_file, settings.daemon)
    try:
        asyncio.run(serve())
    except (RuntimeError, OSError, ValueError) as exc:
        logging.getLogger(__name__).error(
            {"operation": "startup", "status": "error", "reason": str(exc)}
        )
        sys.stderr.write(f"Daemon startup failed: {exc}\n")
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
