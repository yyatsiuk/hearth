"""Passively observe the installer's Chrome and the standalone public fixture browser."""

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from playwright.async_api import Browser, CDPSession


class ChromeTrace:
    def __init__(self, filename: str, source: str, extension_id: str | None = None) -> None:
        self.path = Path(filename)
        self.source = source
        self.extension_id = extension_id
        self.pid: int | None = None
        self.targets: dict[str, str] = {}

    def record(self, event: str, **fields: object) -> None:
        row = dict(
            time=datetime.now(UTC).isoformat(timespec="milliseconds"),
            source=self.source,
            pid=self.pid,
            event=event,
            **fields,
        )
        with self.path.open("a", encoding="utf-8") as out:
            out.write(json.dumps(row) + "\n")

    def target_info(self, message: dict[str, Any]) -> None:
        info = message["targetInfo"]
        target, url = info["targetId"], urlsplit(info["url"])
        if (
            info["type"] == "service_worker"
            and url.scheme == "chrome-extension"
            and url.hostname == self.extension_id
        ):
            kind = "worker"
        elif info["type"] != "page":
            return
        elif url.scheme == "chrome-extension":
            kind = "extension"
        elif url.scheme in {"http", "https"} and url.hostname in {
            "127.0.0.1",
            "127.0.0.2",
            "localhost",
        }:
            kind = "fixture"
        else:
            kind = "other"
        previous = self.targets.get(target)
        if kind != previous:
            event = "worker-target-start" if kind == "worker" else "tab-created"
            self.record("tab-kind" if previous else event, target=target, kind=kind)
            self.targets[target] = kind

    def removed(self, message: dict[str, Any]) -> None:
        target = message["targetId"]
        if kind := self.targets.pop(target, None):
            self.record(
                "worker-target-end" if kind == "worker" else "tab-removed", target=target, kind=kind
            )

    async def observe(self, browser: Browser | None) -> CDPSession:
        assert browser
        pipe = await browser.new_browser_cdp_session()
        info = (await pipe.send("SystemInfo.getProcessInfo"))["processInfo"]
        self.pid = next(p["id"] for p in info if p["type"] == "browser")
        self.record("chrome-start")
        pipe.on("Target.targetCreated", self.target_info)
        pipe.on("Target.targetInfoChanged", self.target_info)
        pipe.on("Target.targetDestroyed", self.removed)
        await pipe.send("Target.setDiscoverTargets", {"discover": True})
        return pipe

    def ended(self) -> None:
        if self.pid is not None:
            try:
                os.kill(self.pid, 0)
            except ProcessLookupError:
                for target, kind in self.targets.items():
                    event = "worker-target-end" if kind == "worker" else "tab-removed"
                    self.record(event, target=target, kind=kind, via="browser-exit")
                self.record("chrome-end")
            else:
                self.record("chrome-close-returned")
