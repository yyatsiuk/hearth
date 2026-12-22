"""`hearth mcp` around its server: the opening of a session is answered from a store while the
server imports, and every other byte passes through.

The process keeps the client's stdin and stdout to itself and gives the server two pipes in
their place, so the server is the same code with or without this. Only the standard library is
imported before the server is. Windows cannot poll a pipe and runs the server without it.
"""

import os
import select
import signal
import sys
import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import suppress

from hearth.mcp.opening import Opening
from hearth.mcp.opening_store import OpeningStore

_CHUNK = 65536


def _chunks(source: int, returned: int | None = None) -> Iterator[bytes]:
    """What `source` delivers until it ends. With `returned`, also stop once a byte arrived
    there and `source` holds nothing more: a process the server started may keep it open."""
    if sys.platform == "win32":
        raise NotImplementedError("Windows has no poll(); it runs the server without a relay")
    waiting = select.poll()
    waiting.register(source, select.POLLIN)
    if returned is not None:
        waiting.register(returned, select.POLLIN)
    last = False
    while True:
        ready = dict(waiting.poll(0 if last else None))
        if source in ready:
            try:
                chunk = os.read(source, _CHUNK)
            except BlockingIOError:
                continue
            except OSError:
                return  # the other side is gone, as at end of input
            if not chunk:
                return
            yield chunk
        elif last:
            return
        if returned is not None and returned in ready:
            waiting.unregister(returned)
            last = True


def _lines(chunks: Iterator[bytes]) -> Iterator[bytes]:
    """Whole lines, each with its newline; last, whatever ended without one."""
    held: list[bytes] = []
    for chunk in chunks:
        *whole, rest = chunk.split(b"\n")
        if whole:
            yield b"".join((*held, whole[0], b"\n"))
            yield from (line + b"\n" for line in whole[1:])
            held = []
        if rest:
            held.append(rest)
    if held:
        yield b"".join(held)


def _write(target: int, data: bytes) -> bool:
    """Write all of it; False once nobody reads."""
    view = memoryview(data)
    while view:
        try:
            view = view[os.write(target, view) :]
        except BlockingIOError:
            select.select((), (target,), ())
        except OSError:
            return False
    return True


class _Relay:
    """Takes the client's streams and leaves pipes where the server looks for them."""

    def __init__(self, opening: Opening) -> None:
        self._opening = opening
        self._writing = threading.Lock()
        client_in, self._client_out = os.dup(0), os.dup(1)
        server_in, feed = os.pipe()
        replies, server_out = os.pipe()
        returned, self._return = os.pipe()
        os.dup2(server_in, 0)
        os.dup2(server_out, 1)
        os.close(server_in)
        os.close(server_out)
        threading.Thread(target=self._take_requests, args=(client_in, feed), daemon=True).start()
        self._answering = threading.Thread(
            target=self._take_replies, args=(replies, returned), daemon=True
        )
        self._answering.start()

    def _send(self, data: bytes) -> bool:
        with self._writing:
            return _write(self._client_out, data)

    def _take_requests(self, client: int, server: int) -> None:
        try:
            for line in _lines(_chunks(client)):
                answer = self._opening.request(line)
                if answer is not None:
                    self._send(answer)
                if not _write(server, line):
                    return
        finally:
            self._opening.client_left()
            os.close(server)  # end of input for the server

    def _take_replies(self, server: int, returned: int) -> None:
        try:
            for line in _lines(_chunks(server, returned)):
                sent = self._opening.reply(line)
                if sent is not None and not self._send(sent):
                    return  # the client stopped reading
                self._opening.save()
        finally:
            os.close(server)  # a server that still writes gets the broken pipe it would have

    def finish(self) -> None:
        """The server has returned: deliver what it wrote and hand stdout back."""
        with suppress(OSError, ValueError):
            sys.stdout.flush()
        os.dup2(self._client_out, 1)
        os.write(self._return, b"x")
        self._answering.join()


def _listed_own() -> bool:
    server = sys.modules.get("hearth.mcp.server")
    return server is not None and bool(server.lists_packaged_tools())


def relay(arguments: Sequence[str], serve: Callable[[], None]) -> None:
    """Run `serve`, which serves MCP on stdin and stdout, behind the stored opening."""
    # A client that leaves sends SIGINT first and waits. Nothing here needs finishing.
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    opening = Opening(OpeningStore(arguments), _listed_own)
    session = _Relay(opening)
    failed = False
    try:
        serve()
    except Exception:
        failed = True
        raise
    finally:
        session.finish()
        opening.close(failed=failed)
