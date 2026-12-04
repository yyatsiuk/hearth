"""CDP process and target events for a disposable Python-driven browser."""

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from playwright.async_api import Browser, CDPSession


class ChromeTrace:
    """Observe page and fixture worker targets through a browser-level CDP session."""

    def __init__(self, filename: str, source: str, extension_id: str | None = None) -> None:
        self.path = Path(filename)
        self.source = source
        self.session = f"{source}-{os.getpid()}"
        self.initial = True
        self.pid: int | None = None
        self.pids: list[int] = []
        self.pages: dict[str, str] = {}
        self.workers: set[str] = set()
        self.extension_id = extension_id

    def record(self, event: str, **fields: object) -> None:
        row = {
            "time": datetime.now(UTC).isoformat(timespec="milliseconds"),
            "source": self.source,
            "session": self.session,
            "pid": self.pid,
            "event": event,
            **fields,
        }
        with self.path.open("a", encoding="utf-8") as output:
            output.write(json.dumps(row, separators=(",", ":")) + "\n")

    def target_info(self, message: dict[str, Any]) -> None:
        info = message["targetInfo"]
        target = info["targetId"]
        url = urlsplit(info["url"])
        if (
            info["type"] == "service_worker"
            and url.scheme == "chrome-extension"
            and url.hostname == self.extension_id
            and target not in self.workers
        ):
            self.workers.add(target)
            self.record(
                "worker-target-start",
                target=target,
                via="initial-discovery" if self.initial else "target-reported",
            )
        if info["type"] != "page":
            return
        if url.scheme == "chrome-extension":
            kind = "extension"
        elif url.scheme in {"http", "https"} and url.hostname in {
            "127.0.0.1",
            "127.0.0.2",
            "localhost",
        }:
            kind = "fixture"
        else:
            kind = "other"
        if target not in self.pages:
            self.record(
                "tab-created",
                target=target,
                kind=kind,
                via="initial-discovery" if self.initial else "target-created",
            )
        elif kind != self.pages[target]:
            self.record("tab-kind", target=target, kind=kind)
        self.pages[target] = kind

    def removed(self, message: dict[str, Any]) -> None:
        target = message["targetId"]
        if target in self.workers:
            self.workers.remove(target)
            self.record("worker-target-end", target=target, via="target-destroyed")
        if (kind := self.pages.pop(target, None)) is not None:
            self.record("tab-removed", target=target, kind=kind, via="target-destroyed")

    async def snapshot(self, pipe: CDPSession, event: str) -> None:
        info = (await pipe.send("SystemInfo.getProcessInfo"))["processInfo"]
        self.pid = next(proc["id"] for proc in info if proc["type"] == "browser")
        self.pids = [proc["id"] for proc in info]
        self.record(event, pids=self.pids)

    async def observe(self, browser: Browser | None) -> CDPSession:
        assert browser
        browser.on("disconnected", lambda _: self.record("browser-disconnected"))
        pipe = await browser.new_browser_cdp_session()
        await self.snapshot(pipe, "chrome-start")
        pipe.on("Target.targetCreated", self.target_info)
        pipe.on("Target.targetInfoChanged", self.target_info)
        pipe.on("Target.targetDestroyed", self.removed)
        await pipe.send("Target.setDiscoverTargets", {"discover": True})
        self.initial = False
        return pipe

    def ended(self) -> None:
        living = []
        for pid in self.pids:
            try:
                os.kill(pid, 0)
                living.append(pid)
            except ProcessLookupError:
                pass
        if self.pid is None or self.pid in living:
            self.record("chrome-close-returned", pids=living)
            return
        for target, kind in self.pages.items():
            self.record("tab-removed", target=target, kind=kind, via="browser-exit")
        for target in self.workers:
            self.record("worker-target-end", target=target, via="browser-exit")
        self.record("chrome-end", pids=living)
