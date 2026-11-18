"""One bounded reader invocation, without shell interpretation or automatic retries."""

import asyncio
import json
import math
import os
import shlex
import signal
import time
from contextlib import suppress

from evals.walls.data import Row, timed_out

MAX_OUTPUT_BYTES = 8 * 1024 * 1024
MAX_STDERR_BYTES = 16 * 1024


def command_argv(command: str, url: str) -> list[str]:
    argv = shlex.split(command)
    if (
        not argv
        or argv.count("{url}") != 1
        or any("{url}" in arg and arg != "{url}" for arg in argv)
    ):
        raise ValueError("Reader command must contain exactly one standalone {url} argument")
    return [url if arg == "{url}" else arg for arg in argv]


def hearth_command(path: str) -> str:
    # A per-request override preserves the daemon's shared machine-policy identity.
    return shlex.join(
        [
            path,
            "scrape",
            "{url}",
            "--fresh",
            "--no-fallback",
            "--no-browser-recovery",
            "--browser",
            "public",
            "--json",
        ]
    )


def read(command: str, url: str, timeout: float) -> Row:
    """Synchronous public interface; async callers use read_async."""
    return asyncio.run(read_async(command, url, timeout))


async def _capture(stream: asyncio.StreamReader, limit: int, *, tail: bool = False) -> bytes:
    captured = bytearray()
    while chunk := await stream.read(64 * 1024):
        captured.extend(chunk)
        if len(captured) > limit:
            if not tail:
                raise ValueError("output_limit")
            del captured[:-limit]
    return bytes(captured)


async def _collect(process: asyncio.subprocess.Process) -> tuple[bytes, bytes]:
    assert process.stdout is not None and process.stderr is not None
    stdout = asyncio.create_task(_capture(process.stdout, MAX_OUTPUT_BYTES))
    stderr = asyncio.create_task(_capture(process.stderr, MAX_STDERR_BYTES, tail=True))
    exited = asyncio.create_task(_leader_exit(process))
    tasks = (stdout, stderr, exited)
    try:
        await asyncio.gather(*tasks)
        await process.wait()
        return stdout.result(), stderr.result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def _leader_exit(process: asyncio.subprocess.Process) -> None:
    # Process.wait() can await inherited pipe EOF. returncode observes the leader's
    # exit independently, so a helper cannot turn a completed answer into a timeout.
    while process.returncode is None:  # noqa: ASYNC110 - asyncio exposes no separate exit event
        await asyncio.sleep(0.01)
    _kill_group(process)


def _kill_group(process: asyncio.subprocess.Process) -> None:
    # The child owns a new session. Kill helpers even if its leader already exited.
    with suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGKILL)


async def read_async(command: str, url: str, deadline_s: float) -> Row:
    argv = command_argv(command, url)
    if not math.isfinite(deadline_s) or deadline_s <= 0:
        raise ValueError("timeout must be finite and positive")
    started = time.perf_counter()
    process = None
    try:
        creation = asyncio.create_task(
            asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,
            )
        )
        try:
            process = await asyncio.shield(creation)
        except asyncio.CancelledError:
            # Cancellation can arrive after the OS starts a child but before asyncio
            # returns its handle. Keep ownership so the finally block kills its group.
            process = await creation
            raise
        async with asyncio.timeout(deadline_s):
            stdout, stderr = await _collect(process)
        row = _answer(stdout, process.returncode)
        if stderr:
            row = {**row, "stderr": stderr.decode("utf-8", errors="replace")}
    except TimeoutError:
        row = {"status": "timeout", "markdown": "", "reason": "deadline"}
    except (OSError, ValueError) as exc:
        # Do not persist exceptions that might echo argv or environment values.
        reason = "output_limit" if str(exc) == "output_limit" else type(exc).__name__
        row = {"status": "no_answer", "markdown": "", "reason": reason}
    finally:
        if process is not None:
            _kill_group(process)
            # A paused, full pipe can delay Process.wait() even after SIGKILL. Drain
            # remaining bytes with bounded storage before waiting for transport closure.
            assert process.stdout is not None and process.stderr is not None
            await asyncio.gather(
                _capture(process.stdout, MAX_STDERR_BYTES, tail=True),
                _capture(process.stderr, MAX_STDERR_BYTES, tail=True),
                process.wait(),
            )
    return {**row, "ms": round((time.perf_counter() - started) * 1000)}


def _answer(stdout: bytes, returncode: int | None) -> Row:  # noqa: PLR0911 - early validation exits
    text = stdout.decode("utf-8", errors="replace").strip()
    missing: Row = {"status": "no_answer", "markdown": "", "returncode": returncode}
    if not text or returncode is None or returncode < 0:
        return missing
    try:
        doc = json.loads(text)
    except ValueError:
        # A successful process can still print an MCP error or a CLI diagnostic.
        return {**missing, "reason": "invalid_answer"}
    if not isinstance(doc, dict) or not isinstance(doc.get("status"), str) or not doc["status"]:
        return {**missing, "reason": "invalid_answer"}
    markdown = doc.get("markdown", "")
    if not isinstance(markdown, str) or (
        doc["status"] == "ok" and (returncode != 0 or "markdown" not in doc)
    ):
        return {**missing, "reason": "invalid_answer"}
    diagnostics = doc.get("diagnostics") or {}
    warnings = (
        diagnostics.get("warnings", doc.get("warnings", []))
        if isinstance(diagnostics, dict)
        else doc.get("warnings", [])
    )
    warnings = warnings if isinstance(warnings, list) else []
    block = doc.get("block") or {}
    row = {
        **_response_fields(doc),
        "status": doc["status"],
        "markdown": markdown,
        "returncode": returncode,
        "tier": doc.get("tier"),
        "cached": doc.get("cached", False),
        "kind": block.get("kind") if isinstance(block, dict) else None,
        "warnings": [w[:500] for w in warnings[:100] if isinstance(w, str)],
    }
    if row["cached"] or row["tier"] == "cache":
        return {
            **row,
            "status": "no_answer",
            "reported_status": doc["status"],
            "reason": "cached_result",
            "markdown": "",
        }
    if timed_out(row):
        return {**row, "status": "timeout", "reported_status": doc["status"]}
    return row


def _response_fields(doc: Row) -> Row:
    fields: Row = {}
    status = doc.get("http_status")
    if isinstance(status, int) and 100 <= status <= 599:
        fields["http_status"] = status
    meta = doc.get("meta")
    for value in (
        doc.get("retry_after"),
        meta.get("retry_after") if isinstance(meta, dict) else None,
        meta.get("probe_retry_after") if isinstance(meta, dict) else None,
    ):
        if isinstance(value, str) and value.strip():
            fields["retry_after"] = value.strip()[:500]
            break
    return fields
