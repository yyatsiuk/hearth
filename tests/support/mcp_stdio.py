"""One `hearth mcp` process driven line by line, for the tests of its opening answers."""

import json
import os
import subprocess
import sys
import tempfile
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from queue import Empty, Queue
from threading import Thread
from typing import Any

from hearth.config import hearth_home

ENTRY = "from hearth.launch import main; main()"
# What the console script of an install made before this launcher runs.
CLI_ENTRY = "from hearth.cli import app; app()"

# The server's import waits for a file, so whatever is answered before it came from the store.
HOLD = """
import importlib.abc, os, pathlib, sys, time
class Hold(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if name == "hearth.mcp.server":
            pathlib.Path(os.environ["OPENING_HELD"]).touch()
            while not os.path.exists(os.environ["OPENING_RELEASE"]):
                time.sleep(0.005)
        return None
sys.meta_path.insert(0, Hold())
"""

META = {
    "io.modelcontextprotocol/protocolVersion": "2026-07-28",
    "io.modelcontextprotocol/clientInfo": {"name": "opening-test", "version": "1"},
    "io.modelcontextprotocol/clientCapabilities": {},
}


def request(ident: int | str, method: str, **params: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": ident, "method": method, "params": params}


def modern(first_id: int = 0, meta: Mapping[str, Any] = META) -> list[dict[str, Any]]:
    """The requests Claude Code opens a session with."""
    wanted = {"toolsListChanged": True, "promptsListChanged": True}
    listen = request("listen:0", "subscriptions/listen", _meta=meta, notifications=wanted)
    return [
        request(first_id, "server/discover", _meta=meta),
        listen,
        request(first_id + 1, "tools/list", _meta=meta),
        request(first_id + 2, "prompts/list", _meta=meta),
        request(first_id + 3, "resources/list", _meta=meta),
    ]


def legacy() -> list[dict[str, Any]]:
    """An `initialize` handshake and the tool list."""
    hello = {"protocolVersion": "2025-06-18", "capabilities": {}}
    hello["clientInfo"] = {"name": "opening-test", "version": "1"}
    return [
        request(0, "initialize", **hello),
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        request(1, "tools/list"),
    ]


def store_file() -> Path:
    return hearth_home() / "mcp-opening.json"


def stored_answers() -> dict[str, str]:
    try:
        answers: dict[str, str] = json.loads(store_file().read_bytes())["answers"]
    except FileNotFoundError:
        return {}
    return answers


class Session:
    def __init__(
        self,
        entry: str = ENTRY,
        args: Sequence[str] = ("mcp",),
        env: Mapping[str, str] | None = None,
        *,
        held: bool = False,
    ) -> None:
        self.marks = Path(tempfile.mkdtemp(prefix="opening-", dir=hearth_home()))  # goes with it
        extra = {
            "OPENING_HELD": str(self.marks / "held"),
            "OPENING_RELEASE": str(self.marks / "release"),
        }
        self.errors = (self.marks / "stderr").open("wb")
        self.process = subprocess.Popen(
            [sys.executable, "-c", (HOLD if held else "") + entry, *args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self.errors,
            env={**os.environ, **extra, **(env or {})},
        )
        self.lines: Queue[bytes] = Queue()
        self.reader = Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self) -> None:
        assert self.process.stdout is not None
        for line in self.process.stdout:
            self.lines.put(line)

    def send(self, message: Mapping[str, Any] | bytes) -> None:
        assert self.process.stdin is not None
        data = message if isinstance(message, bytes) else json.dumps(message).encode() + b"\n"
        self.process.stdin.write(data)
        self.process.stdin.flush()

    def line(self, timeout: float = 30) -> bytes | None:
        end = time.monotonic() + timeout
        while True:
            try:
                return self.lines.get(timeout=0.05)
            except Empty:
                ended = not self.reader.is_alive() and self.lines.empty()
                if ended or time.monotonic() > end:
                    return None

    def ask(self, message: Mapping[str, Any]) -> bytes:
        self.send(message)
        line = self.line()
        assert line is not None, self.stderr()
        return line

    def open(self, messages: Sequence[Mapping[str, Any]]) -> list[bytes]:
        """Send each message, waiting for the reply to each request."""
        replies = []
        for message in messages:
            self.send(message)
            if "id" in message:
                line = self.line()
                assert line is not None, self.stderr()
                replies.append(line)
        return replies

    def wait_until_held(self) -> None:
        for _ in range(3000):
            if (self.marks / "held").exists():
                return
            assert self.process.poll() is None, self.stderr()
            self.reader.join(0.01)
        raise AssertionError("the server was never imported: " + self.stderr())

    def release(self) -> None:
        (self.marks / "release").touch()

    def stderr(self) -> str:
        return (self.marks / "stderr").read_text(encoding="utf-8", errors="replace")

    def close(self) -> int:
        """End of input, then the exit status. Whatever was still to come stays in `lines`."""
        assert self.process.stdin is not None
        self.release()
        if not self.process.stdin.closed:
            self.process.stdin.close()
        code = self.process.wait(timeout=30)
        self.reader.join(5)
        return code

    def __enter__(self) -> "Session":
        return self

    def __exit__(self, *exc: object) -> None:
        if self.process.poll() is None:
            self.process.kill()
            self.process.wait(timeout=10)
        self.errors.close()


def record(
    messages: Sequence[Mapping[str, Any]],
    args: Sequence[str] = ("mcp",),
    env: Mapping[str, str] | None = None,
) -> list[bytes]:
    """One ordinary session that leaves its opening in the store; returns the server's replies."""
    wanted = sum("id" in message for message in messages)
    with Session(args=args, env=env) as session:
        replies = session.open(messages)
        assert session.close() == 0, session.stderr()
    assert len(stored_answers()) >= wanted, session.stderr()
    return replies
