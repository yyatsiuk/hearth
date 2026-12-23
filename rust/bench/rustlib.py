"""The Rust library as Python calls it: `call(name, data)`. Builds it first when a source file is
newer."""

from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
from functools import cache
from pathlib import Path

CORE = Path(os.environ.get("HEARTH_RUST_CORE", Path(__file__).resolve().parents[1] / "core"))

# With HEARTH_RUST_TRIAL=1 Python answers the stages that wait for a parcel (by_python.py):
# join_check.py only.
TRIAL = ["--features", "trial"] if os.environ.get("HEARTH_RUST_TRIAL") else []


class LeftToPython(Exception):
    """Rust hands the page back; the message is the reason that is counted."""


def built() -> Path:
    target = Path(os.environ.get("CARGO_TARGET_DIR", CORE / "target"))
    done = subprocess.run(  # noqa: S603 - our own build
        [shutil.which("cargo") or "cargo", "build", "--release", "--offline", "--quiet", *TRIAL],
        cwd=CORE,
        env={**os.environ, "CARGO_TARGET_DIR": str(target)},
        check=False,
    )
    if done.returncode:
        raise SystemExit("the Rust library does not build")
    return target / "release/libhearth_core.dylib"


@cache
def library() -> ctypes.CDLL:
    lib = ctypes.CDLL(str(built()))
    lib.hearth_call.argtypes = [
        ctypes.c_char_p,
        ctypes.c_size_t,
        ctypes.c_char_p,
        ctypes.c_size_t,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_size_t),
    ]
    lib.hearth_free.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
    lib.hearth_free.restype = None
    return lib


def call(name: str, data: bytes) -> bytes:
    lib, place, size = library(), ctypes.c_void_p(), ctypes.c_size_t()
    code = lib.hearth_call(name.encode(), len(name.encode()), data, len(data), place, size)
    try:
        reply = ctypes.string_at(place, size.value)
    finally:
        lib.hearth_free(place, size)
    if code == 1:
        raise LeftToPython(reply.decode())
    if code:
        raise RuntimeError(f"fault in Rust: {reply.decode()}")
    return reply
