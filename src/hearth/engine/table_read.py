"""Spool a focused oversized table within the normal direct reader's admission and deadline."""

import asyncio
import json
import sys
import tempfile
from contextlib import suppress
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import psutil

from hearth.config import hearth_home
from hearth.engine import direct
from hearth.engine.detect import detect
from hearth.engine.direct import BodyTooLarge, DirectClient, RawResource, content_kind
from hearth.engine.documents import stats
from hearth.models import Document
from hearth.read_focus import Focus
from hearth.request_budget import current_budget, request_deadline

TRANSFER_LIMIT = 96 * 1024**2
RESULT_LIMIT = 2400


def table_url(url: str) -> bool:
    return urlsplit(url).path.lower().endswith((".csv", ".xlsx"))


class _TableDownload(DirectClient):
    """Borrow the direct reader's connection pool and feedback, changing only body storage."""

    def __init__(self, source: DirectClient, path: Path) -> None:
        self.gate, self.client = source.gate, source.client
        self._data_only = False
        self._public_html = False
        self.path = path

    async def _body(self, response: httpx.Response, max_bytes: int | None) -> bytes:
        mime = response.headers.get("content-type", "").partition(";")[0].strip().lower()
        if response.status_code != 200 or mime not in {
            "",
            "text/plain",
            "text/csv",
            "application/csv",
            "application/octet-stream",
            "application/vnd.ms-excel",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        }:
            return await super()._body(response, max_bytes)
        if response.headers.get("content-encoding", "identity").lower().strip() != "identity":
            raise httpx.DecodingError("Encoded HTTP responses are refused")
        size = response.headers.get("content-length", "")
        if size.isdecimal() and int(size) > TRANSFER_LIMIT:
            raise BodyTooLarge(f"Table exceeds size cap of {TRANSFER_LIMIT} bytes")
        stream = response.aiter_bytes if response.is_stream_consumed else response.aiter_raw
        prefix = b""
        cap = TRANSFER_LIMIT
        with self.path.open("wb") as output:
            async for chunk in stream(64 * 1024):
                if not prefix:
                    prefix = chunk
                    # A mislabelled web page or non-table must keep its ordinary cap.
                    if content_kind(chunk, mime) == "html" or (
                        not chunk.startswith(b"PK\x03\x04") and b"\0" in chunk
                    ):
                        cap = direct.TEXT_CAP
                if output.tell() + len(chunk) > cap:
                    raise BodyTooLarge(f"Response exceeds size cap of {cap} bytes")
                output.write(chunk)
        if self.path.stat().st_size <= direct.TEXT_CAP:
            data = self.path.read_bytes()
            self.path.unlink()
            return data
        return prefix


async def _worker(path: Path, focus: Focus, encoding: str, deadline: float) -> str:
    # Pass the question over stdin. The only path the child receives is daemon-generated.
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "hearth.engine.table_scan",
        str(path),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    payload = json.dumps([focus.query, min(focus.limit, RESULT_LIMIT), encoding]).encode()
    communication = asyncio.create_task(process.communicate(payload))
    child = psutil.Process(process.pid)
    try:
        async with asyncio.timeout_at(deadline):
            while not communication.done():
                await asyncio.wait({communication}, timeout=0.1)
                with suppress(psutil.NoSuchProcess):
                    if not communication.done() and child.memory_info().rss > 256 * 1024**2:
                        raise ValueError("Table parser exceeded 256 MiB of memory")
            body, _ = communication.result()
    finally:
        if process.returncode is None:
            with suppress(ProcessLookupError):
                process.kill()
        await asyncio.gather(communication, return_exceptions=True)
        await process.wait()
    if process.returncode:
        raise ValueError("Table is unreadable or exceeds the parser limits")
    return body.decode()


async def fetch_table(
    source: DirectClient, url: str, focus: Focus | None, timeout_s: float, deadline: float
) -> tuple[RawResource, Document | None]:
    if focus is None or not table_url(url):
        return await source.fetch(url, timeout=timeout_s), None
    root = hearth_home() / "run" / "tables"
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root) as directory:
        path = Path(directory) / "input"
        raw = await _TableDownload(source, path).fetch(url, timeout=timeout_s)
        if not path.exists():
            return raw, None
        mime = raw.headers.get("content-type", "")
        text = "" if raw.body.startswith(b"PK\x03\x04") else raw.body.decode(errors="replace")
        # The same detector that judges direct reads must approve the prefix before
        # potentially expensive table parsing. Status and headers still take precedence.
        verdict = detect(raw.status, raw.headers, raw.final_url, "", text, "", requested_url=url)
        if verdict.status != "ok":
            return raw, Document(
                url=url,
                final_url=raw.final_url,
                status=verdict.status,
                tier="direct",
                http_status=raw.status,
                fetched_at=raw.fetched_at,
                block=verdict.block,
            )
        encoding = (
            httpx.Response(200, headers={"content-type": mime}).charset_encoding or "utf-8-sig"
        )
        if (budget := current_budget.get()) is not None:
            # A large download can spend most of the ordinary read on transfer.
            # Reserve one scan window; extend_to enforces the caller's hard ceiling.
            budget.extend_to(timeout_s)
        result = await _worker(path, focus, encoding, request_deadline(deadline))
        return raw, Document(
            url=url,
            final_url=raw.final_url,
            status="ok",
            tier="direct",
            http_status=raw.status,
            fetched_at=raw.fetched_at,
            content_type="office" if not text else "text",
            markdown=result,
            stats=stats(result),
            meta={"focused_read": "true"},
        )
