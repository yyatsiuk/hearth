"""Retained source bytes for focused reads, pinned until the query worker exits."""

import asyncio
import hashlib
import json
import logging
import os
import sys
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from hearth.config import CacheSettings, hearth_home
from hearth.egress.context import cache_partition
from hearth.engine.table.delimited import Declared
from hearth.models import ScrapeOptions
from hearth.ports import Gatekeeper
from hearth.system.files import disk_size, private_mode, remove_tree
from hearth.system.locks import try_lock
from hearth.text.urls import normalize_url

log = logging.getLogger(__name__)
# "zip" is a zipped data file: a CSV with its side files (FAOSTAT's bulk downloads);
# "gzip" a gzipped CSV (the UN's WPP2024 CSV files).
type TableKind = Literal["office", "text", "other_office", "zip", "gzip"]


class TableSource(BaseModel):
    model_config = ConfigDict(frozen=True)
    final_url: str
    hops: tuple[str, ...]
    fetched_at: datetime
    mime: str = ""  # Older manifests came only from files above the inline cap.
    encoding: str
    kind: TableKind
    # What the server said of the file's layout (delimited.py); older manifests say nothing.
    delimiter: str = ""
    header: bool = True

    @property
    def declared(self) -> Declared:
        return Declared(self.delimiter, self.header)

    async def check_hops(self, gate: Gatekeeper) -> None:
        for hop in self.hops:
            admission = await gate.allows(hop)
            if not admission.allowed:
                raise PermissionError(admission.reason or "Cached source denied by policy")


class _Entry(BaseModel):
    source: TableSource
    expires: float


@asynccontextmanager
async def _locked(path: Path) -> AsyncIterator[None]:
    with path.open("a", encoding="utf-8") as handle:
        while True:
            if try_lock(handle):
                break
            await asyncio.sleep(0.05)
        yield


def _discard(entry: Path) -> bool:
    """Remove an entry; False when Windows refuses because a worker still holds its body.

    This runs on the event loop, so it does not wait for the worker.
    """
    try:
        remove_tree(entry, held_s=0)
    except PermissionError:
        if sys.platform != "win32":
            raise
        return False
    return True


class TableStore:
    def __init__(self, url: str, settings: CacheSettings) -> None:
        self.root = hearth_home() / "cache" / "tables"
        self.root.mkdir(parents=True, exist_ok=True, mode=private_mode(self.root))
        identity = json.dumps([normalize_url(url), cache_partition()]).encode()
        self.key = hashlib.sha256(identity).hexdigest()
        self.entry = self.root / self.key
        self.settings = settings

    @asynccontextmanager
    async def downloading(self) -> AsyncIterator[None]:
        # Fixed lock stripes bound lock-file growth. The process releases its lock on exit.
        async with _locked(self.root / (self.key[:2] + ".lock")):
            yield

    def _manifest(self) -> _Entry | None:
        try:
            return _Entry.model_validate_json((self.entry / "meta").read_bytes())
        except FileNotFoundError:
            return None
        except ValidationError as exc:
            log.warning("Invalid table manifest (%s)", type(exc).__name__)
            return None

    async def since(self, fetched_at: datetime) -> TableSource | None:
        """An older client can cache a new full document without refreshing the source file."""
        async with _locked(self.root / "index.lock"):
            entry = self._manifest()
            if entry is None:
                return None
            if entry.source.fetched_at >= fetched_at and time.time() < entry.expires:
                return entry.source
            _discard(self.entry)
            return None

    async def pin(self, path: Path, options: ScrapeOptions, started: float) -> TableSource | None:
        async with _locked(self.root / "index.lock"):
            self._make_room(self.settings.max_bytes)
            entry = self._manifest()
            if entry is not None:
                created = entry.source.fetched_at.timestamp()
                now = time.time()
                young = options.max_age_s is None or now - created < options.max_age_s
                if now < entry.expires and (created >= started or (young and not options.fresh)):
                    # An interrupted eviction can leave metadata after its body is gone.
                    with suppress(FileNotFoundError):
                        os.link(self.entry / "body", path)
                        return entry.source
            with suppress(FileNotFoundError):
                _discard(self.entry)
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
        self.entry.mkdir(mode=private_mode(self.entry))
        try:
            # The manifest is written last. A killed writer leaves a removable miss.
            os.link(path, self.entry / "body")
            (self.entry / "meta").write_bytes(meta)
            if _footprint(self.entry) > self.settings.max_bytes:
                _discard(self.entry)
                return
            self._make_room(self.settings.max_bytes)
        except OSError:
            _discard(self.entry)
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
            if _discard(entry):
                used -= size


def _footprint(entry: Path) -> int:
    # A streamed file can occupy more blocks than its byte length, even after closing.
    stats = (file.stat() for file in entry.iterdir())
    return sum(disk_size(stat) for stat in stats)
