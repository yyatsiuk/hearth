"""The page read in Rust, behind a switch that is on by default (`[reading] core`).

`either` runs the Rust read or today's Python one. Rust answers for a whole page or not at all: a
page it does not read (None) goes to Python from the start, and the reason is counted. The library
is a file beside this module in the builds made for one system (rust/release.py). An installation
from source has none: Python then reads every page, as with a library that does not fit, and the log
says so once. `compare` reads each page both
ways, keeps Python's answer and counts the fields that differ; it is for measuring, not for daily
use.
"""

from __future__ import annotations

import ctypes
import json
import logging
import sys
import threading
import unicodedata
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, get_args

from hearth.engine.snapshot import steps
from hearth.models import Document, ScrapeOptions

log = logging.getLogger(__name__)

Mode = Literal["python", "rust", "compare"]
MODES: tuple[str, ...] = get_args(Mode)
LIBRARY = Path(__file__).with_name(
    {"darwin": "libhearth_core.dylib", "win32": "hearth_core.dll"}.get(
        sys.platform, "libhearth_core.so"
    )
)
# The letter tables of the Pythons whose page read was compared with the library's: 3.12 to 3.15.
# The library has those of 3.13 and brings them along. The others differ in characters that Unicode
# added in 2023 to 2025, such as rare Chinese ones; a page without them reads the same.
UNICODES = frozenset({"15.0.0", "15.1.0", "16.0.0", "17.0.0"})
# What this module and the library must agree on: the two commands, their first line, their reply,
# and how a page reads. Raise it with every change of the Python page read that can change a page
# (tests/unit/engine/test_core_in_step.py tells): rust/release.py then builds nothing until the
# library has the change and the number too (rust/core/src/ffi.rs).
INTERFACE = 10
FAULT = "fault"
_LEFT, _FAULT = 1, 2


class LeftToPythonError(Exception):
    """Rust does not read this page; the message is the reason that is counted."""


class Library:
    """The shared library's one function: a command and bytes in, bytes out, without the
    interpreter's lock.
    """

    def __init__(self, path: Path) -> None:
        self._library = ctypes.CDLL(str(path))
        self._library.hearth_call.argtypes = [
            ctypes.c_char_p,
            ctypes.c_size_t,
            ctypes.c_char_p,
            ctypes.c_size_t,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_size_t),
        ]
        self._library.hearth_free.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
        self._library.hearth_free.restype = None

    def call(self, command: str, data: bytes) -> bytes:
        place, size, name = ctypes.c_void_p(), ctypes.c_size_t(), command.encode()
        code = self._library.hearth_call(name, len(name), data, len(data), place, size)
        try:
            reply = ctypes.string_at(place, size.value)
        finally:
            self._library.hearth_free(place, size)
        if code == _LEFT:
            raise LeftToPythonError(reply.decode())
        if code == _FAULT:
            raise RuntimeError(reply.decode())
        return reply


@dataclass
class _Core:
    """Which read is on, and what happened to the pages since the process started."""

    mode: Mode = "python"
    library: Library | None = None
    lock: threading.Lock = field(default_factory=threading.Lock)
    counts: Counter[str] = field(default_factory=Counter)

    def count(self, what: str) -> None:
        with self.lock:
            self.counts[what] += 1


_core = _Core()


def _open(path: Path) -> Library:
    if not path.is_file():
        raise FileNotFoundError("this build of hearth has no library")
    library = Library(path)
    made = json.loads(library.call("version", b""))["interface"]
    if made != INTERFACE:
        raise ValueError(f"it has interface {made}, this hearth needs {INTERFACE}")
    if unicodedata.unidata_version not in UNICODES:
        # Letters, digits and blanks are decided by Unicode's tables.
        raise ValueError(f"it was not compared with Unicode {unicodedata.unidata_version}")
    return library


def use(mode: Mode, library: Path | None = None) -> str | None:
    """Switch the read for this process. Gives the reason when the library cannot be used and Python
    reads instead.
    """
    with _core.lock:
        _core.mode, _core.library = "python", None
        steps.keep(False)
        if mode == "python":
            return None
        try:
            _core.library = _open(library or LIBRARY)
        except (
            OSError,
            AttributeError,
            ValueError,
            KeyError,
            LeftToPythonError,
        ) as problem:
            log.warning(
                "The Rust page read is off, Python reads every page (%s)", type(problem).__name__
            )
            return f"The Rust page read is off, Python reads every page: {problem}"
        _core.mode = mode
        steps.keep(True)
    return None


def active() -> bool:
    return _core.mode != "python"


def counts() -> dict[str, int]:
    """Pages by what happened: `read`, `left: REASON`, `different: FIELD`; empty while the read is
    in Python.
    """
    with _core.lock:
        return dict(_core.counts.most_common())


def reset_counts() -> None:
    with _core.lock:
        _core.counts.clear()


def leave(reason: str) -> None:
    """Count a page that this side does not hand to Rust."""
    _core.count(f"left: {reason}")


def either(rust: Callable[[], Document | None], python: Callable[[], Document]) -> Document:
    """The document of one page, from whichever read is on."""
    if _core.mode == "python":
        return python()
    made = rust()
    if made is not None and _core.mode == "rust":
        return made
    document = python()
    if made is not None:
        _compare(document, made)
    return document


def _compare(python: Document, rust: Document) -> None:
    left, right = python.model_dump(), rust.model_dump()
    # The order of the metadata is part of the reply; a dict's own comparison ignores it.
    left["meta"], right["meta"] = list(left["meta"].items()), list(right["meta"].items())
    different = [name for name in left if left[name] != right[name]]
    _core.count("same" if not different else "not the same")
    for name in different:
        _core.count(f"different: {name}")


def asked(
    options: ScrapeOptions, settle_ms: int | None, *, include_selections: bool
) -> dict[str, Any]:
    return {
        "full": options.mode == "full",
        "links": options.include_links,
        "images": options.include_images,
        "screenshots": options.screenshots,
        "settle_ms": settle_ms,
        "selections": include_selections,
    }


def read(
    command: Literal["read_html", "read_capture"],
    head: Mapping[str, Any],
    parts: tuple[bytes, ...],
    captured_at: datetime,
) -> Document | None:
    """One page through the library: a line of JSON and the bytes it announces. None: Python must
    read it.
    """
    library = _core.library
    if library is None:
        return None
    line = {**head, "captured_at": captured_at.isoformat(), "parts": [len(part) for part in parts]}
    try:
        # ensure_ascii: half of a surrogate pair in an address survives as an escape, and Rust
        # leaves such a page.
        reply = library.call(command, b"\n".join((json.dumps(line).encode(), b"".join(parts))))
    except LeftToPythonError as reason:
        leave(str(reason))
        return None
    except RuntimeError as problem:
        # The library's message names a line of its own code, never the page (ffi.rs).
        _fault(str(problem))
        return None
    try:
        document = Document.model_validate({**json.loads(reply), "fetched_at": captured_at})
    except (ValueError, TypeError):
        # The error quotes the page, so only its kind is told.
        _fault("its reply is not a document")
        return None
    _core.count("read")
    return document


def _fault(problem: str) -> None:
    log.error("The Rust page read failed; Python reads the page: %s", problem)
    _core.count(FAULT)
