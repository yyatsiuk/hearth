"""Hold one build of the stdio client across in-place updates to its installation."""

import asyncio
import logging
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from threading import Lock
from typing import Literal

from hearth import registry
from hearth.config.connected_browser.catalog import hold_layouts
from hearth.daemon.build import LOADED_BUILD, build_id
from hearth.mcp.packaged_catalog import declarations

logger = logging.getLogger(__name__)
type LoadState = Literal["whole", "outdated", "not loaded"]


def install_changed() -> bool:
    return build_id() != LOADED_BUILD


def _hold_packaged_inputs() -> None:
    declarations()
    registry.loaded()  # Which optional tools this installation can list.
    hold_layouts()  # Used by Settings and when rendering a recovered shop page.


def hold_catalog() -> None:
    # Data-only edits don't move the daemon build ID. Hold the packaged inputs before the
    # handshake, but apply the user's settings when the first offline list actually runs.
    try:
        _hold_packaged_inputs()
    except Exception as exc:
        # Retry in the worker, which classifies and reports an incomplete installation.
        logger.debug("Packaged client inputs unavailable at startup (%s)", type(exc).__name__)


def _load_discovery() -> None:
    _hold_packaged_inputs()
    from hearth.daemon.client import catalog_once  # noqa: F401, PLC0415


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
            "Could not load the whole Hearth client (%s); using lazy imports.", type(exc).__name__
        )
        return "not loaded"
    return "outdated" if install_changed() else "whole"


class SessionBuild:
    def __init__(self) -> None:
        self._lock = Lock()
        self._discovery: Future[LoadState] | None = None
        self._future: Future[LoadState] | None = None

    @staticmethod
    def _finish(discovery: Future[LoadState]) -> LoadState:
        state = discovery.result()
        return _checked_load(_load_client) if state == "whole" else state

    def start(self) -> Future[LoadState]:
        """One worker per process, released as soon as the imports finish."""
        with self._lock:
            if self._future is None:
                worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="hearth-client-load")
                self._discovery = worker.submit(_checked_load, _load_discovery)
                self._future = worker.submit(self._finish, self._discovery)
                worker.shutdown(wait=False)
            return self._future

    async def can_list_from_daemon(self) -> bool:
        # The socket path may exist immediately after initialize. Never run a newly
        # imported catalog transport until it has passed its own identity check.
        load = self.start()
        if load.done():
            return load.result() != "outdated"
        assert self._discovery is not None  # Both stages were submitted together.
        return await asyncio.shield(asyncio.wrap_future(self._discovery)) != "outdated"
