"""SearXNG as a child of the daemon: started by the first search, gone with the daemon.

It takes 0.6 to 0.9 s to start (busy M-series Mac, 2026-12-24), about half of it to fetch its
list of tracking parameters into the new folder each start gets, and holds about 85 MB. So a
session that only reads pages never pays for it, and a first search hardly notices.

It is reached through an httpx transport: the search client asks its configured address as ever,
and each request goes to the port this start was given.
"""

import asyncio
import logging
import os
import secrets
import socket
import sys
import tempfile
import time
from asyncio.subprocess import DEVNULL, PIPE, Process
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

import httpx

from hearth.config.private_files import private_directory
from hearth.daemon.searxng_main import UNCONFINED
from hearth.policy.gate import PolicyGate
from hearth.setup.files import search_settings_content
from hearth.setup.searxng_program import Program, python_in, runs_program
from hearth.system.files import is_link, owned_by_user, remove_tree

logger = logging.getLogger(__name__)
_LAUNCHER = Path(__file__).with_name("searxng_main.py")
_START_S = 30.0
_STOP_S = 2.0
# After this many failures within the window, searches fail at once until the oldest is past.
_FAILURES, _WINDOW_S = 3, 300.0
_ERROR_CHARS = 4000


class SearxngStopped(httpx.ConnectError):
    """The program does not run, and why."""


@dataclass(frozen=True)
class _Running:
    process: Process
    port: int
    disabled: tuple[str, ...]
    errors: "asyncio.Task[bytes]"


def _command(program: Program, writable: Path) -> list[str]:
    # -I: nothing from the caller's environment or folder is imported.
    python = [str(python_in(program.folder)), "-I", "-B", "-X", "utf8", str(_LAUNCHER)]
    folders = (program.folder / "src", program.control, writable, Path.home(), program.home)
    return [*python, *map(str, folders)]


async def _last_errors(process: Process) -> bytes:
    """Keep its pipe empty, and only the end in memory: later lines name what was searched."""
    assert process.stderr is not None
    kept = b""
    while text := await process.stderr.read(4096):
        kept = (kept + text)[-_ERROR_CHARS:]
    return kept


class SearxngProgram(httpx.AsyncBaseTransport):
    def __init__(
        self,
        program: Program,
        disabled: Callable[[], tuple[str, ...]],
        *,
        command: Callable[[Program, Path], list[str]] = _command,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._program, self._disabled = program, disabled
        self._command, self._clock = command, clock
        self._http = httpx.AsyncHTTPTransport(trust_env=False)
        self._lock = asyncio.Lock()
        self._running: _Running | None = None
        self._failed: tuple[float, ...] = ()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        running = await self._ready()
        try:
            return await self._http.handle_async_request(_sent_to(running.port, request))
        except (httpx.NetworkError, httpx.RemoteProtocolError):
            # Did it end under this request, or is one connection at fault?
            with suppress(TimeoutError):
                await asyncio.wait_for(running.process.wait(), 0.5)
            if running.process.returncode is None:
                raise
        running = await self._ready()  # every request is a GET, so it can be asked again
        return await self._http.handle_async_request(_sent_to(running.port, request))

    async def aclose(self) -> None:
        async with self._lock:
            await self._stop()
        await self._http.aclose()

    async def _ready(self) -> _Running:
        async with self._lock:
            disabled = self._disabled()
            running = self._running
            if running is not None:
                ended = running.process.returncode
                if ended is None and running.disabled == disabled:
                    return running
                if ended is not None:
                    self._note_failure(f"exit {ended}")
                await self._stop()  # also for another engine choice: it reads that at its start
            if self._program.state() == "missing":
                raise SearxngStopped("SearXNG is not completely installed. Run hearth setup.")
            self._refuse_if_failing()
            try:
                self._running = await self._start(disabled)
            except (OSError, SearxngStopped) as exc:
                self._note_failure(str(exc))
                raise SearxngStopped(f"SearXNG did not start. {exc}") from exc
            return self._running

    def _note_failure(self, reason: str) -> None:
        logger.warning({"operation": "searxng", "status": "error", "reason": reason})
        self._failed = (*self._failed, self._clock())[-_FAILURES:]

    def _refuse_if_failing(self) -> None:
        if len(self._failed) == _FAILURES and self._clock() - self._failed[0] < _WINDOW_S:
            raise SearxngStopped(
                f"SearXNG stopped {_FAILURES} times within {_WINDOW_S / 60:.0f} minutes."
            )

    async def _start(self, disabled: tuple[str, ...]) -> _Running:
        data = _new_folder(self._program.data)
        settings = private_directory(self._program.control) / "settings.yml"
        for stale in (settings, settings.with_name(UNCONFINED)):
            stale.unlink(missing_ok=True)
        # Only a new file: never through a link someone put there.
        with settings.open("xb") as output:
            output.write(search_settings_content(disabled))
        port = _free_port()
        process = await asyncio.create_subprocess_exec(
            *self._command(self._program, data),
            cwd=data,
            env=_environment(data, settings, port),
            stdin=PIPE,
            stdout=DEVNULL,
            stderr=PIPE,
        )
        running = _Running(process, port, disabled, asyncio.create_task(_last_errors(process)))
        try:
            await self._answering(running)
        except BaseException:
            await _end(running)
            raise
        return running

    async def _answering(self, running: _Running) -> None:
        url, process = f"http://127.0.0.1:{running.port}/healthz", running.process
        deadline = time.monotonic() + _START_S
        async with httpx.AsyncClient(trust_env=False, timeout=1) as client:
            while process.returncode is None and time.monotonic() < deadline:
                with suppress(httpx.TransportError):
                    if (await client.get(url)).is_success and process.returncode is None:
                        return
                await asyncio.sleep(0.02)
        if process.returncode is None:
            raise SearxngStopped(f"It did not answer within {_START_S:.0f} s.")
        # Nothing has been searched yet, so its last line holds no query.
        said = (await running.errors).decode(errors="replace").strip().splitlines()
        raise SearxngStopped(said[-1][:300] if said else f"It ended with {process.returncode}.")

    async def _stop(self) -> None:
        running, self._running = self._running, None
        if running is not None:
            await _end(running)


def own_searxng(home: Path, gate: PolicyGate) -> SearxngProgram | None:
    """None: search asks the server at `search.searxng_url`, which someone else runs."""
    program = Program(home.resolve())
    if not runs_program(program.home, gate.settings.search) or not program.chosen:
        return None
    return SearxngProgram(program, lambda: gate.settings.search.disabled_engines)


async def _end(running: _Running) -> None:
    process = running.process
    with suppress(ProcessLookupError):
        process.terminate()
    try:
        await asyncio.wait_for(process.wait(), _STOP_S)
    except TimeoutError:
        with suppress(ProcessLookupError):
            process.kill()
        await process.wait()
    finally:
        running.errors.cancel()


def _new_folder(parent: Path) -> Path:
    """The program could have put anything in its last folder, or a link in its place, so that
    is removed unread and each start gets another one. A kept cache would also lose the list of
    tracking parameters: SearXNG empties it when the secret changes and still marks it loaded."""
    private_directory(parent)
    if parent.resolve() != parent or not owned_by_user(parent.lstat()):
        raise SearxngStopped(f"{parent} is a link or belongs to someone else. Remove it.")
    for earlier in parent.iterdir():
        if is_link(earlier) or not earlier.is_dir():
            earlier.unlink()
        else:
            remove_tree(earlier)
    return Path(tempfile.mkdtemp(prefix="run-", dir=parent))


def _free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def _environment(data: Path, settings: Path, port: int) -> dict[str, str]:
    """Only what it needs: no key, token or proxy address of the person's shell reaches it."""
    return {
        "HOME": str(data),
        "TMPDIR": str(data),
        "PATH": "",
        "LANG": os.getenv("LANG", "C.UTF-8" if sys.platform == "linux" else "en_US.UTF-8"),
        "SEARXNG_SETTINGS_PATH": str(settings),
        "SEARXNG_SECRET": secrets.token_hex(32),
        "SEARXNG_BIND_ADDRESS": "127.0.0.1",
        "SEARXNG_PORT": str(port),
    }


def _sent_to(port: int, request: httpx.Request) -> httpx.Request:
    headers = httpx.Headers(request.headers)
    headers["Host"] = f"127.0.0.1:{port}"
    return httpx.Request(
        request.method,
        request.url.copy_with(scheme="http", host="127.0.0.1", port=port),
        headers=headers,
        stream=request.stream,
        extensions=request.extensions,
    )
