"""Hold one build of the stdio client across in-place updates to its installation."""

import asyncio
import logging
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from threading import Lock
from typing import Literal

from mcp.types import Tool

from hearth.config.connected_browser.catalog import hold_layouts
from hearth.daemon.build import LOADED_BUILD, build_id
from hearth.mcp.packaged_catalog import (
    Declarations,
    declarations,
    optional_definitions,
    registered_tools,
)

logger = logging.getLogger(__name__)
type LoadState = Literal["whole", "outdated", "not loaded"]


def install_changed() -> bool:
    return build_id() != LOADED_BUILD


def restart_notice() -> str | None:
    installed = build_id()
    if installed == LOADED_BUILD:
        return None
    return (
        f"Hearth was updated after this session started (running {LOADED_BUILD}, installed "
        f"{installed}) and this server is restarting. Call the tool again, or if Hearth is "
        "unavailable, reconnect it (Claude Code: /mcp, choose hearth, Reconnect) or start "
        "a new session."
    )


def hold_catalog(*, retry: bool = False) -> Declarations | None:
    # Data-only edits don't move the build ID. Each reader caches a successful hold.
    failures: list[str] = []

    def hold[T](filename: str, read: Callable[[], T]) -> T | None:
        try:
            return read()
        except Exception as exc:
            message = " ".join(str(exc).splitlines())
            failures.append(f"{filename} ({type(exc).__name__}: {message})")
            return None

    data = hold("catalog.json", declarations)
    hold("shops.toml", hold_layouts)
    if failures:
        logger.log(
            logging.WARNING if retry else logging.DEBUG,
            "Could not hold packaged client data: %s",
            ", ".join(failures),
        )
    return data


def _discover_tools() -> tuple[Tool, ...]:
    try:
        registrations = registered_tools()
    finally:
        data = hold_catalog(retry=True)
    return optional_definitions(data, registrations)


def _load_transport() -> None:
    from hearth.daemon.client import catalog_once  # noqa: F401, PLC0415
    from hearth.tools.catalog import finish_catalog  # noqa: F401, PLC0415


def _load_client() -> None:
    # The first request, the error path, and the renderer for an interrupted batch. Typed
    # replies and truncated tables otherwise import extra renderers only for those rows.
    import hearth.answers.data.reply  # noqa: PLC0415
    import hearth.daemon.batch_recovery  # noqa: PLC0415
    import hearth.daemon.one_shot  # noqa: PLC0415
    import hearth.engine.table.excerpt  # noqa: PLC0415
    import hearth.engine.table.selection  # noqa: PLC0415
    import hearth.tools.errors  # noqa: F401, PLC0415


def _checked_load(load: Callable[[], None]) -> LoadState:
    try:
        load()
    except Exception as exc:
        if install_changed():
            return "outdated"
        logger.warning(
            "Could not load the whole Hearth client (%s: %s); using lazy imports.",
            type(exc).__name__,
            exc,
        )
        return "not loaded"
    return "outdated" if install_changed() else "whole"


class SessionBuild:
    def __init__(self) -> None:
        self.optional: tuple[Tool, ...] | Exception = ()
        self._lock = Lock()
        self._discovery: Future[LoadState] | None = None
        self._future: Future[LoadState] | None = None

    def _load_discovery(self) -> None:
        try:
            self.optional = _discover_tools()
        except Exception as exc:
            self.optional = exc
            raise
        _load_transport()

    @staticmethod
    def _finish(discovery: Future[LoadState]) -> LoadState:
        state = discovery.result()
        return _checked_load(_load_client) if state == "whole" else state

    def start(self) -> Future[LoadState]:
        """One worker per process, released as soon as the imports finish."""
        with self._lock:
            if self._future is None:
                worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="hearth-client-load")
                self._discovery = worker.submit(_checked_load, self._load_discovery)
                self._future = worker.submit(self._finish, self._discovery)
                worker.shutdown(wait=False)
            return self._future

    async def discovery_state(self) -> LoadState:
        # Both the optional registrations and the catalog transport need a verified load.
        load = self.start()
        assert self._discovery is not None  # Both stages were submitted together.
        state = await asyncio.shield(asyncio.wrap_future(self._discovery))
        return "outdated" if load.done() and load.result() == "outdated" else state
