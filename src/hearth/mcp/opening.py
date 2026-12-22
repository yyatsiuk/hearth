"""Which opening requests the store answers, and what the server's own answer changes.

The store answers only while every earlier request of the opening was answered from it, so
replies keep their order, and never after a request outside the opening. The server gets every
line. Its reply to a request the store answered is dropped when it is the same one; when it
differs, the stored one is replaced, a changed list is announced and the store answers nothing
more in this session. This imports the standard library only.
"""

import json
import threading
from collections.abc import Callable
from typing import Any, NamedTuple

from hearth.mcp.opening_store import OpeningStore

_LISTEN = "subscriptions/listen"
_OPENING = frozenset(
    {
        "initialize",
        "server/discover",
        _LISTEN,
        "tools/list",
        "prompts/list",
        "resources/list",
        "resources/templates/list",
    }
)
_ACKNOWLEDGED = "notifications/subscriptions/acknowledged"
_SUBSCRIPTION = "io.modelcontextprotocol/subscriptionId"


class _Awaited(NamedTuple):
    method: str
    key: str
    sent: bytes | None  # what the store answered; None when the server has to


def _parse(line: bytes) -> dict[str, Any] | None:
    try:
        message = json.loads(line)
    except (ValueError, RecursionError):
        return None
    return message if isinstance(message, dict) else None


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _head(ident: object) -> bytes:
    """How the server's reply to this request begins."""
    return b'{"jsonrpc":"2.0","id":%s,' % json.dumps(ident).encode()


def _answerable(ident: object) -> bool:
    # The ids every JSON writer spells the same way.
    if type(ident) is int:
        return True
    return (
        type(ident) is str
        and ident.isascii()
        and ident.isprintable()
        and not {'"', "\\"} & set(ident)
    )


def _subscription(message: dict[str, Any]) -> object:
    try:
        return message["params"]["_meta"][_SUBSCRIPTION]
    except (KeyError, TypeError):
        return None


class Opening:
    """One session's opening. `listed_own` says whether the server's last tool list is this
    build's; another one is not stored."""

    def __init__(self, store: OpeningStore, listed_own: Callable[[], bool]) -> None:
        self._store = store
        self._listed_own = listed_own
        self._lock = threading.Lock()
        self._awaited: dict[str, _Awaited] = {}  # by the request id as JSON
        self._first = ""
        self._listening: object = None
        self._open = True  # no request outside the opening has been seen
        self._trusted = True  # no stored answer has differed from the server's
        self._left = False  # the client's input has ended
        self._answered = False  # the server has written something

    def request(self, line: bytes) -> bytes | None:
        """Take a line from the client; return the stored answer to send now, if any."""
        with self._lock:
            if not self._open or not line.strip():
                return None
            message = _parse(line)
            if message is not None:
                method = message.get("method")
                # Notifications, replies to the server's own requests, and pings.
                if method is None or "id" not in message or method == "ping":
                    return None
                if isinstance(method, str) and method in _OPENING:
                    return self._opening_request(message, method)
            self._open = False
            return None

    def _opening_request(self, message: dict[str, Any], method: str) -> bytes | None:
        ident = message["id"]
        body = _canonical({name: value for name, value in message.items() if name != "id"})
        self._first = self._first or body
        listening = method == _LISTEN
        if listening:
            self._listening = ident
        name = _canonical(ident)
        # The acknowledgement names its stream by this id, so there it is part of the request.
        key = self._store.key(self._first, body, name if listening else "")
        waiting = any(awaited.sent is None for awaited in self._awaited.values())
        stored = None
        if self._trusted and not waiting and name not in self._awaited and _answerable(ident):
            stored = self._store.get(key)
        self._awaited[name] = _Awaited(method, key, stored)
        if stored is None or listening:
            return stored
        return _head(ident) + stored

    def client_left(self) -> None:
        """No more input. The server now fails what it has not answered, which says nothing
        about the stored answers."""
        with self._lock:
            self._left = True

    def reply(self, line: bytes) -> bytes | None:
        """Take a line from the server; return what the client gets in its place."""
        with self._lock:
            self._answered = True
            message = _parse(line) if self._awaited else None
            if message is None:
                return line
            if message.get("method") == _ACKNOWLEDGED:
                return self._acknowledged(message, line)
            if "method" in message or "id" not in message:
                return line
            return self._responded(message, line)

    def _acknowledged(self, message: dict[str, Any], line: bytes) -> bytes | None:
        name = _canonical(_subscription(message))
        awaited = self._awaited.get(name)
        if awaited is None or awaited.method != _LISTEN:
            return line
        return self._settle(name, line, line)

    def _responded(self, message: dict[str, Any], line: bytes) -> bytes | None:
        name = _canonical(message["id"])
        awaited = self._awaited.get(name)
        if awaited is None:
            return line
        if awaited.method == _LISTEN:  # the stream ended without an acknowledgement
            del self._awaited[name]
            if not self._left:
                self._store.put(awaited.key, None)
            return line
        head = _head(message["id"])
        kept = line[len(head) :] if "result" in message and line.startswith(head) else None
        return self._settle(name, kept, line)

    def _settle(self, name: str, kept: bytes | None, line: bytes) -> bytes | None:
        """The server answered an opening request; `kept` is what a store would send for it."""
        awaited = self._awaited.pop(name)
        if awaited.sent is not None and (kept == awaited.sent or (kept is None and self._left)):
            return None
        if kept is not None and awaited.method == "tools/list" and not self._listed_own():
            kept = None
        self._store.put(awaited.key, kept)
        if awaited.sent is None:
            return line
        self._trusted = False
        return self._announcement(awaited.method)

    def _announcement(self, method: str) -> bytes | None:
        if not method.endswith("/list"):
            return None  # nothing announces a greeting; the next session gets the new one
        kind = method.partition("/")[0]
        note: dict[str, Any] = {"jsonrpc": "2.0", "method": f"notifications/{kind}/list_changed"}
        if self._listening is not None:
            note["params"] = {"_meta": {_SUBSCRIPTION: self._listening}}
        return json.dumps(note, separators=(",", ":")).encode() + b"\n"

    def save(self) -> None:
        """Store what changed, once no request is waiting on the server."""
        with self._lock:
            if all(awaited.sent is not None for awaited in self._awaited.values()):
                self._store.save()

    def close(self, *, failed: bool) -> None:
        with self._lock:
            if failed and not self._answered:
                self._store.discard()  # a server that cannot start is not spoken for again
            else:
                self._store.save()
