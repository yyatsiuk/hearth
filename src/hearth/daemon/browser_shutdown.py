"""Keep the identities of this daemon's browsers until its socket may be released."""

import asyncio
import os
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI

from hearth.daemon.processes import OwnedProcess, owner_alive, profile_owner, terminate, under_roots
from hearth.engine.browser.chrome import chrome_executable


class BrowserShutdown:
    def __init__(self, root: Path, chrome_app: Path | None) -> None:
        self.root = root.absolute()
        executable = chrome_executable(chrome_app.expanduser()) if chrome_app else None
        self.executable = executable.resolve() if executable else None
        self.before: list[OwnedProcess] = []

    def owned(self) -> list[OwnedProcess]:
        if not self.root.is_dir():
            return []
        return [
            item
            for item in under_roots((self.root,), self.executable)
            if item.kind == "Chrome"
            and profile_owner(item.directory) == os.getpid()
            and owner_alive(os.getpid(), item.process)
        ]

    def watch(self, app: FastAPI) -> None:
        lifespan = app.router.lifespan_context

        @asynccontextmanager
        async def watched(server: FastAPI) -> AsyncIterator[Mapping[str, Any]]:
            async with lifespan(server) as state:
                try:
                    yield state if state is not None else {}
                finally:
                    # Uvicorn has drained requests. Capture before service.close() can delete
                    # a profile or lose a driver connection while Chrome is still running.
                    self.before = await asyncio.to_thread(self.owned)

        app.router.lifespan_context = watched

    def finish(self) -> None:
        terminate(set(self.before + self.owned()))
