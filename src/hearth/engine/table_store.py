"""Retained source bytes for focused reads, pinned until the query worker exits."""

import asyncio
import fcntl
import hashlib
import json
import logging
import os
import shutil
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from hearth.config import CacheSettings, hearth_home
from hearth.egress.context import cache_partition
from hearth.models import ScrapeOptions
from hearth.policy import normalize_url

log = logging.getLogger(__name__)


class TableSource(BaseModel):
    model_config = ConfigDict(frozen=True)
    final_url: str
    hops: tuple[str, ...]
    fetched_at: datetime
    encoding: str
    kind: Literal["office", "text"]


class _Entry(BaseModel):
    source: TableSource
    expires: float


@asynccontextmanager
async def _locked(path: Path) -> AsyncIterator[None]:
    with path.open("a") as handle:
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                await asyncio.sleep(0.05)
        yield


class TableStore:
    def __init__(self, url: str, settings: CacheSettings) -> None:
        self.root = hearth_home() / "cache" / "tables"
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        identity = json.dumps([normalize_url(url), cache_partition()]).encode()
        self.key = hashlib.sha256(identity).hexdigest()
        self.entry = self.root / self.key
        self.settings = settings

    @asynccontextmanager
    async def downloading(self) -> AsyncIterator[None]:
        # Fixed lock stripes bound lock-file growth. The process releases its lock on exit.
        async with _locked(self.root / (self.key[:2] + ".lock")):
            yield

    async def pin(self, path: Path, options: ScrapeOptions, started: float) -> TableSource | None:
        async with _locked(self.root / "index.lock"):
            self._make_room(self.settings.max_bytes)
            try:
                manifest = (self.entry / "meta").read_bytes()
                entry = _Entry.model_validate_json(manifest)
                created = entry.source.fetched_at.timestamp()
                now = time.time()
                young = options.max_age_s is None or now - created < options.max_age_s
                if now < entry.expires and (created >= started or (young and not options.fresh)):
                    os.link(self.entry / "body", path)
                    return entry.source
            except FileNotFoundError:
                pass  # A cache miss, including an interrupted publication.
            except ValidationError as exc:
                log.warning("Discarding invalid table manifest (%s)", type(exc).__name__)
            with suppress(FileNotFoundError):
                shutil.rmtree(self.entry)
            return None

    async def publish(self, path: Path, source: TableSource) -> None:
        async with _locked(self.root / "index.lock"):
            try:
                self._publish(path, source)
            except OSError as exc:
                # The private download is still available to this caller's worker.
                log.warning("Table cache write failed (%s)", type(exc).__name__)

    def _publish(self, path: Path, source: TableSource) -> None:
        expires = source.fetched_at.timestamp() + self.settings.ttl_file_s
        meta = _Entry(source=source, expires=expires).model_dump_json().encode()
        if self.settings.ttl_file_s <= 0:
            return
        self.entry.mkdir(mode=0o700)
        try:
            # The manifest is written last. A killed writer leaves a removable miss.
            os.link(path, self.entry / "body")
            (self.entry / "meta").write_bytes(meta)
            if _footprint(self.entry) > self.settings.max_bytes:
                shutil.rmtree(self.entry)
                return
            self._make_room(self.settings.max_bytes)
        except OSError:
            shutil.rmtree(self.entry)
            raise

    def _make_room(self, budget: int) -> None:
        entries = []
        for entry in self.root.iterdir():
            if entry.is_dir():
                entries.append((entry.stat().st_mtime_ns, entry, _footprint(entry)))
        used = sum(size for _, _, size in entries)
        for _, entry, size in sorted(entries):
            if used <= budget:
                break
            shutil.rmtree(entry)
            used -= size


def _footprint(entry: Path) -> int:
    # A streamed file can occupy more blocks than its byte length, even after closing.
    stats = (file.stat() for file in entry.iterdir())
    return sum(max(stat.st_size, stat.st_blocks * 512) for stat in stats)
