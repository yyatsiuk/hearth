"""The other side of core/src/parcels/join/by_python.rs: answers a stage that Rust does not have
yet, in the middle of a read.

`register(library)` hands Rust the function to ask. The page's nodes live here under their Rust
numbers, so a node that Rust sends back is the same Python object that a stage gave: the page read
looks nodes up by `id(node)`.
"""

from __future__ import annotations

import ctypes
import importlib
import json
import struct
from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from dataclasses import fields, is_dataclass
from datetime import date, datetime
from functools import cache
from typing import Any

import source_map
from parcels import rust_function

from hearth import models
from hearth.engine.extract.markdown import _Emitter
from hearth.text.links import link_cleaner

ASK = ctypes.CFUNCTYPE(
    None,
    ctypes.c_void_p,
    ctypes.c_size_t,
    ctypes.POINTER(ctypes.c_void_p),
    ctypes.POINTER(ctypes.c_size_t),
)
KINDS = ("Node", "ContentNode", "Inline", "Block", "ScriptDelimiter")
asked: Counter[str] = Counter()  # which stages Python answered, for the report


@cache
def _functions() -> dict[str, Callable[..., Any]]:
    """Every function of the page read by its Rust name; loaded when first asked."""
    return {
        rust_function(key): key for key, item in source_map.items().items() if item.kind != "Assign"
    }  # type: ignore[misc]


@cache
def _held(key: str) -> Any:
    module, name = key.split(":")
    return getattr(importlib.import_module(module), name)


@cache
def _classes() -> dict[str, Any]:
    known = {
        key.split(":")[1]: _held(key)
        for key, item in source_map.items().items()
        if item.kind == "ClassDef"
    }
    return known | {
        name: getattr(models, name)
        for name in ("Document", "DocStats", "Diagnostics", "BlockInfo", "ScrapeOptions")
    }


class Pages:
    """One page's nodes in both numberings."""

    def __init__(self) -> None:
        self.nodes: dict[int, Any] = {}
        self.numbers: dict[int, int] = {}
        self.rows: list[list[Any]] = []
        self.length = 0

    def forget(self) -> None:
        self.nodes.clear()
        self.numbers.clear()

    def learn(self, number: int, node: Any) -> None:
        self.nodes[number] = node
        self.numbers[id(node)] = number

    def build(self, row: list[Any]) -> Any:
        kind, tag, text, attrs, styles, rect, shadow, seen, frame_url, value, backend, kids = row
        made, children = _classes()[KINDS[kind]], tuple(self.nodes[k] for k in kids)
        if kind:
            return made(tag=tag, text=text, attrs=dict(attrs), children=children)
        return made(
            tag=tag,
            text=text,
            attrs=dict(attrs),
            styles=dict(styles),
            rect=None if rect is None else _classes()["Rect"](*map(float, rect)),
            children=children,
            shadow_root=shadow,
            was_visible=seen,
            frame_url=frame_url,
            input_value=value,
            backend_node_id=backend,
        )

    # from Rust
    def read(self, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        [(key, inner)] = value.items()
        plain: dict[str, Callable[[Any], Any]] = {
            "f": float,
            "n": self.nodes.__getitem__,
            "l": lambda held: tuple(map(self.read, held)),
            "s": lambda held: frozenset(map(self.read, held)),
            "m": lambda held: {self.read(k): self.read(v) for k, v in held},
            "r": self.made,
        }
        return plain[key](inner)

    def made(self, inner: Any) -> Any:
        """One object of a class, from its name and its fields."""
        name, held = inner
        if name == "datetime":
            return datetime.fromisoformat(held[0][1])
        if name == "Panels":  # asked by identity
            held = [[k, v] for k, v in held if k != "bodies"]
            bodies = {id(self.read(k)): self.read(v) for k, v in dict(inner[1])["bodies"]["m"]}
            return _classes()[name](bodies=bodies, **{k: self.read(v) for k, v in held})
        return _classes()[name](**{k: self.read(v) for k, v in held})

    # to Rust
    def node(self, node: Any) -> int:
        if (known := self.numbers.get(id(node))) is not None and self.nodes[known] is node:
            return known
        kids = [self.node(child) for child in node.children]
        kind = KINDS.index(type(node).__name__)
        row: list[Any] = [kind, node.tag, node.text, list(node.attrs.items())]
        if kind:
            row += [[], None, False, False, None, None, None]
        else:
            r = node.rect
            row += [
                list(node.styles.items()),
                None if r is None else [repr(float(x)) for x in (r.x, r.y, r.width, r.height)],
                node.shadow_root,
                node.was_visible,
                node.frame_url,
                node.input_value,
                node.backend_node_id,
            ]
        number = self.length + len(self.rows)
        self.rows.append([*row, kids])
        self.learn(number, node)
        return number

    def write(self, value: Any) -> Any:  # noqa: PLR0911 - one line for each kind of value
        name = type(value).__name__
        if value is None or isinstance(value, str | bool | int):
            return value
        if isinstance(value, float):
            return {"f": repr(value)}
        if name in KINDS:
            return {"n": self.node(value)}
        if isinstance(value, datetime | date):
            return {"r": [name, [["iso", value.isoformat()]]]}
        if name == "Panels":
            for body in value.bodies.values():
                self.write(body)
            bodies = [
                [{"n": self.numbers[k]}, self.write(v)]
                for k, v in value.bodies.items()
                if k in self.numbers
            ]
            return {
                "r": [
                    name,
                    [
                        ["bodies", {"m": bodies}],
                        ["missing", self.write(value.missing)],
                        ["tab_warnings", self.write(value.tab_warnings)],
                    ],
                ]
            }
        if hasattr(value, "_asdict"):
            return {"r": [name, [[k, self.write(v)] for k, v in value._asdict().items()]]}
        if is_dataclass(value):
            return {
                "r": [
                    name,
                    [
                        [f.name, self.write(getattr(value, f.name))]
                        for f in fields(value)
                        if f.name != "steps"
                    ],
                ]
            }
        if hasattr(type(value), "model_fields"):
            return {
                "r": [name, [[k, self.write(getattr(value, k))] for k in type(value).model_fields]]
            }
        if isinstance(value, Mapping):
            return {"m": [[self.write(k), self.write(v)] for k, v in value.items()]}
        if isinstance(value, set | frozenset):
            return {"s": [self.write(v) for v in value]}
        return {"l": [self.write(v) for v in value]}

    def answer(self, request: dict[str, Any]) -> dict[str, Any]:
        if request["from"] == 0:
            self.forget()
        for number, row in enumerate(request["rows"], request["from"]):
            if number not in self.nodes:
                self.learn(number, self.build(row))
        self.length, self.rows = request["from"] + len(request["rows"]), []
        stage = request["stage"]
        asked[stage] += 1
        given = {k: self.read(v) for k, v in request["given"]["r"][1]}
        try:
            answer = self.write(_run(stage.split(": ")[1], given))
        except (ValueError, RecursionError) as problem:
            answer, self.rows = {"raise": type(problem).__name__}, []
        return {"rows": self.rows, "answer": answer}


def _run(name: str, given: dict[str, Any]) -> Any:
    if name == "markdown.Emitter":
        return _Emitter(given["tree"], given["options"]).render(given["tree"].root)
    if name in {"distiller.links", "distiller.content"}:
        given["clean"] = link_cleaner()
    answer = _held(_functions()[name])(**given)  # type: ignore[arg-type]
    return tuple(answer) if isinstance(answer, Iterator) else answer


_pages = Pages()
_reply = {"bytes": b""}  # Rust reads it until its next question


@ASK
def _ask(data: int, size: int, place: Any, length: Any) -> None:
    try:
        made = _pages.answer(json.loads(ctypes.string_at(data, size)))
    except Exception as problem:  # a fault of this file: say it here, a callback cannot raise
        print(f"by_python: {type(problem).__name__}: {str(problem)[:300]}", flush=True)
        made = {"rows": [], "answer": {"raise": "by_python"}}
    _reply["bytes"] = json.dumps(made).encode()
    place[0] = ctypes.cast(ctypes.c_char_p(_reply["bytes"]), ctypes.c_void_p).value
    length[0] = len(_reply["bytes"])


def register(call: Callable[[str, bytes], bytes]) -> None:
    call("by_python", struct.pack("<Q", ctypes.cast(_ask, ctypes.c_void_p).value or 0))
