"""Private Unix-socket daemon entry point."""

import asyncio
import logging
import sys
from collections.abc import Callable
from pathlib import Path

import uvicorn
from starlette.types import ASGIApp, Receive, Scope, Send

from hearth.config import Settings
from hearth.daemon.app import create_app as create_routes
from hearth.daemon.build import package_directory
from hearth.daemon.lifecycle import _startup_lock
from hearth.daemon.logging import configure_logging
from hearth.daemon.paths import paths
from hearth.daemon.sockets import bind_listener, inherited_listener, unlink_owned
from hearth.search import ranker


def _model_version(path: Path) -> tuple[int, int, int, int] | None:
    try:
        info = path.stat()
    except OSError:
        return None  # The model loader reports unreadable files and uses formula ranking.
    return info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def create_app(settings: Settings, shutdown: Callable[[], None]) -> ASGIApp:
    routes = create_routes(settings, shutdown)
    path = package_directory() / "search" / ranker.MODEL_FILE
    previous: tuple[int, int, int, int] | None = None

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        nonlocal previous
        if scope["type"] == "http" and scope["path"] in {
            "/v1/search",
            "/v1/batch-search",
            "/v1/evidence",
        }:
            current = _model_version(path)
            if current != previous:
                ranker.packaged_model.cache_clear()
                previous = current
        await routes(scope, receive, send)

    return app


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
