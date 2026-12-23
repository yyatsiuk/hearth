"""Record what each function of the page read is given and what it answers, from today's Python.

One file for each page: a table of every node seen (each once, however many functions share it), a
table of strings, and the cases. Written to $HEARTH_RUST_BENCH/SET, never into the repository.
Twice over the same pages gives the same files.
usage: record.py SET [SET ...] [--time] [--limit N] [--to FOLDER]
"""

from __future__ import annotations

import argparse
import functools
import hashlib
import importlib
import inspect
import json
import os
import struct
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterator
from datetime import datetime
from itertools import islice
from pathlib import Path
from typing import Any

import lxml.etree
import pages
import source_map
import zstandard
from case_file import Answers, Page, Unrecordable
from parcels import PARCELS, rust_function

from hearth.engine.http_first import extract  # noqa: F401 - loads every module of the page read

# cases of one function on one page, for each kind of answer (nothing, true, false, empty,
# something)
EACH = 40


def kind_of(answer: object) -> str:
    if answer is None or isinstance(answer, bool):
        return str(answer)
    if isinstance(answer, tuple) and len(answer) == 2:  # (tree, removed)
        return f"{answer[0] is None}{bool(answer[1])}"
    return "some" if hasattr(answer, "tag") or answer else "empty"


def _as_json(value: Any) -> bytes:
    return json.dumps(value).encode()


def _as_xml(document: Any) -> bytes:
    return bytes(lxml.etree.tostring(document, encoding="utf-8", with_tail=False))


# Arguments that Rust gets as bytes: Chrome's reply as it comes, and the tree lxml parsed.
BYTES = {
    ("snapshot_page.decode_snapshot", "raw"): _as_json,
    ("http_first_extract.build", "root"): _as_xml,
}


class Fixed(datetime):
    """The clock of a capture: the same on every run, and known to the check."""

    @classmethod
    def now(cls, tz: Any = None) -> Any:
        return pages.READ_AT


class Recorder:
    def __init__(self) -> None:
        self.page: Page | None = None
        self.seen: Counter[tuple[str, str]] = Counter()
        self.calls: Counter[str] = Counter()
        self.lost: Counter[tuple[str, str]] = Counter()
        self.kept: Counter[str] = Counter()
        self.active: set[str] = set()
        self.ready: set[bytes] = set()

    def wrap(self, name: str, function: Callable[..., Any]) -> Callable[..., Any]:
        shape = inspect.signature(function)
        by_clean = {
            p
            for p in shape.parameters
            if p in {"clean", "render"} or "Callable" in str(shape.parameters[p].annotation)
        }

        @functools.wraps(function)
        def recorded(*args: Any, **kwargs: Any) -> Any:
            page = self.page
            if page is None or name in self.active:
                return function(*args, **kwargs)
            self.calls[name] += 1
            if self.calls[name] > 200 and all(
                self.seen[name, k] >= EACH for k in ("True", "False")
            ):
                return function(*args, **kwargs)
            given = shape.bind(*args, **kwargs)
            given.apply_defaults()
            for key, value in given.arguments.items():
                if isinstance(value, Iterator):
                    given.arguments[key] = list(value)
            told = {
                k: v.copy() if type(v) in {list, dict, set} else v
                for k, v in given.arguments.items()
            }
            self.hand_on(name, by_clean, given, told)
            for key, value in told.items():
                if (name, key) in BYTES:
                    told[key] = BYTES[name, key](value)
            told["call"] = function
            self.active.add(name)
            try:
                answer = function(*given.args, **given.kwargs)
                if isinstance(answer, Iterator):
                    answer = list(answer)
                    self.keep(name, told, answer)
                    return iter(answer)
            except Exception as problem:
                self.keep(name, told, problem)
                raise
            finally:
                self.active.discard(name)
            self.keep(name, told, answer)
            return answer

        return recorded

    @staticmethod
    def hand_on(
        name: str, by_clean: set[str], given: inspect.BoundArguments, told: dict[str, Any]
    ) -> None:
        """A function given as an argument is replaced by one that remembers its answers."""
        for key in by_clean & told.keys():
            if callable(told[key]) and (
                getattr(told[key], "__wrapped__", None) is None or name == "markdown_tables.table"
            ):
                given.arguments[key] = told[key] = Answers(told[key])

    def keep(self, name: str, told: dict[str, Any], answer: Any) -> None:
        function, page, kind = told.pop("call"), self.page, kind_of(answer)
        if page is None or self.seen[name, kind] >= EACH:
            return
        self.seen[name, kind] += 1
        try:
            page.meet((told, answer))
            given = page.record(name, told)
            back = (
                struct.pack("<BI", 14, page.string(type(answer).__name__))
                if isinstance(answer, Exception)
                else page.value(answer)
            )
        except (Unrecordable, RecursionError) as why:
            self.lost[name, str(why)] += 1
            return
        mark = hashlib.blake2b(given, digest_size=16).digest()
        if mark not in self.ready:
            self.ready.add(mark)
            page.cases.append(given + back)
            if not any(name == x[0] for x in BYTES):
                page.again.append((function, told))
            else:
                page.again.append((lambda **_: None, {}))
            self.kept[name] += 1

    def install(self) -> dict[str, str]:
        """Put the recorder around every function of every parcel, in each module that holds it."""
        names = {}
        importlib.import_module("hearth.engine.snapshot.page").datetime = Fixed  # type: ignore[attr-defined]
        only = set(os.environ.get("HEARTH_RECORD_ONLY", "").split())  # record these functions alone
        for key in source_map.recorded((*PARCELS, "shared")):
            if only and rust_function(key) not in only:
                continue
            module, item = key.split(":")
            held = getattr(importlib.import_module(module), item)
            if inspect.isclass(held):
                for method, function in list(vars(held).items()):
                    if (
                        inspect.isfunction(function)
                        and not method.startswith("__")
                        and function.__module__ == module
                    ):
                        names[f"{rust_function(key)}.{method}"] = key
                        setattr(held, method, self.wrap(f"{rust_function(key)}.{method}", function))
                continue
            if not inspect.isfunction(held):  # remembered answers: record the function below
                continue
            names[rust_function(key)] = key
            made = self.wrap(rust_function(key), held)
            for other in list(sys.modules.values()):
                if getattr(other, "__name__", "").startswith("hearth"):
                    for name, value in list(vars(other).items()):
                        if value is held:
                            setattr(other, name, made)
        return names

    def read(self, read: Callable[[], Any], timed: bool) -> tuple[bytes, bytes]:
        self.page, self.seen, self.ready = Page(), Counter(), set()
        self.calls.clear()
        try:
            read()
        except (ValueError, RecursionError):
            pass  # a page that Python cannot read either: what ran before it stopped still counts
        finally:
            made, self.page = self.page, None
        return made.bytes(), clock(made.again) if timed else b""


def clock(cases: list[tuple[Callable[..., Any], dict[str, Any]]]) -> bytes:
    """Nanoseconds of each case, the best of three, with Python's own caches warm."""
    out = []
    for function, told in cases:
        best = 2**62
        for _ in range(3):
            given = inspect.signature(function).bind_partial()
            given.arguments.update(
                {
                    k: v.function
                    if isinstance(v, Answers)
                    else v.copy()
                    if type(v) in {list, dict, set}
                    else v
                    for k, v in told.items()
                }
            )
            args, kwargs = given.args, given.kwargs
            started = time.perf_counter_ns()
            try:
                answer = function(*args, **kwargs)
                if isinstance(answer, Iterator):
                    list(answer)
            except Exception:  # noqa: S110 - the case itself records what was raised
                pass
            best = min(best, time.perf_counter_ns() - started)
        out.append(best)
    return struct.pack(f"<{len(out)}Q", *out)


def main() -> None:
    ask = argparse.ArgumentParser()
    ask.add_argument(
        "sets", nargs="+", choices=["corners", "rules", *(s for s in pages.SETS if s != "tests")]
    )
    ask.add_argument("--limit", type=int, default=10_000)
    ask.add_argument(
        "--time",
        action="store_true",
        help="also measure Python on each case (run it through the queue)",
    )
    ask.add_argument("--to", type=Path, default=pages.HOME)
    a = ask.parse_args()
    if a.to != pages.HOME and not a.to.is_absolute():
        raise SystemExit("--to needs a full path outside the repository")
    recorder, digest = Recorder(), hashlib.sha256()
    names = recorder.install()
    for which in a.sets:
        folder = a.to / ("tests" if which in {"corners", "rules"} else which)
        folder.mkdir(parents=True, exist_ok=True)
        started, size, count = time.monotonic(), 0, 0
        for name, read in islice(pages.pages(which), a.limit):
            raw, times = recorder.read(read, a.time)
            digest.update(name.encode() + hashlib.sha256(raw).digest())
            packed = zstandard.ZstdCompressor(level=3).compress(raw)
            (folder / f"{name}.case.zst").write_bytes(packed)
            if a.time:
                (folder / f"{name}.time").write_bytes(times)
            size, count = size + len(packed), count + 1
        took = time.monotonic() - started
        print(f"{which}: {count} pages, {size / 1e6:.1f} MB, {took:.0f} s", flush=True)
    cases, functions = sum(recorder.kept.values()), len(recorder.kept)
    print(f"cases {cases} of {functions} functions; the files' digest {digest.hexdigest()[:16]}")
    quiet = sorted(n for n in names if not recorder.kept[n])
    print("never called on these pages:", len(quiet), " ".join(quiet))
    for (name, why), n in recorder.lost.most_common(20):
        print("not recordable:", name, why, n)


if __name__ == "__main__":
    main()
