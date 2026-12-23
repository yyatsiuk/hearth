"""How a recorded page is written: a table of strings, a table of nodes, and the cases."""

from __future__ import annotations

import struct
from collections.abc import Callable, Mapping
from dataclasses import fields, is_dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from enum import Enum
from typing import Any

KINDS = {"Node": 0, "ContentNode": 1, "Inline": 2, "Block": 3, "ScriptDelimiter": 4}
NONE = 0xFFFFFFFF


class Unrecordable(TypeError):
    """A value the serial form has no word for."""


class Answers:
    """A function handed to a recorded function: it notes each answer it gives."""

    def __init__(self, function: Callable[..., Any]) -> None:
        self.function, self.given = function, []  # type: ignore[var-annotated]

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        answer = self.function(*args, **kwargs)
        self.given.append(([*args, *kwargs.values()], answer))
        return answer


class Page:
    """The tables of one page and its cases."""

    def __init__(self) -> None:
        self.strings: dict[str, int] = {}
        self.nodes: dict[int, int] = {}
        self.held: list[object] = []  # keeps every node alive, so that no id is used twice
        self.rows: list[bytes] = []
        self.cases: list[bytes] = []
        self.again: list[
            tuple[Callable[..., Any], dict[str, Any]]
        ] = []  # to run once more against the clock

    def string(self, text: str) -> int:
        return self.strings.setdefault(text, len(self.strings))

    def pairs(self, held: Mapping[str, str]) -> bytes:
        return struct.pack("<I", len(held)) + b"".join(
            struct.pack("<II", self.string(k), self.string(v)) for k, v in held.items()
        )

    def node(self, node: Any) -> int:
        if (known := self.nodes.get(id(node))) is not None:
            return known
        children = [self.node(child) for child in node.children]
        kind = KINDS[type(node).__name__]
        row = [
            struct.pack("<BII", kind, self.string(node.tag), self.string(node.text)),
            self.pairs(node.attrs),
        ]
        if kind == 0:
            r = node.rect
            row += [
                self.pairs(node.styles),
                struct.pack("<?", r is not None),
                struct.pack("<4d", r.x, r.y, r.width, r.height) if r else b"",
            ]
            row.append(
                struct.pack(
                    "<??Iq",
                    node.shadow_root,
                    node.was_visible,
                    NONE if node.frame_url is None else self.string(node.frame_url),
                    -1 if node.backend_node_id is None else node.backend_node_id,
                )
            )
            row.append(
                struct.pack(
                    "<I", NONE if node.input_value is None else self.string(node.input_value)
                )
            )
        row.append(struct.pack(f"<I{len(children)}I", len(children), *children))
        self.nodes[id(node)] = at = len(self.rows)
        self.rows.append(b"".join(row))
        self.held.append(node)
        return at

    def meet(self, value: Any) -> None:
        """Give every node in a value its number first, so that an `id(node)` beside it can be
        told from a count."""
        if type(value).__name__ in KINDS and hasattr(value, "children"):
            self.node(value)
        elif isinstance(value, Mapping):
            self.meet((*value.keys(), *value.values()))
        elif isinstance(value, tuple | list | set | frozenset):
            for one in value:
                if not isinstance(one, str | int | float | None):
                    self.meet(one)
        elif isinstance(value, Answers):
            self.meet(value.given)
        elif is_dataclass(value) and not isinstance(value, type):
            self.meet([getattr(value, f.name) for f in fields(value) if f.name != "steps"])

    def value(self, value: Any) -> bytes:  # noqa: PLR0911 - one line for each kind of value
        if value is None:
            return b"\0"
        if value is True or value is False:
            return b"\2" if value else b"\1"
        kind = type(value)
        if kind is str:
            return struct.pack("<BI", 6, self.string(value))
        if isinstance(value, Enum):
            return self.record(kind.__name__, {"name": value.name})
        if isinstance(value, int):
            if (
                value in self.nodes
                or 2**32 <= value < 2**34
                or 0x600000000000 <= value < 0x610000000000
            ):
                # An `id(node)`: macOS puts objects at these addresses. Of a node this case does not
                # hold, only that.
                known = self.nodes.get(value)
                return (
                    struct.pack("<BI", 4, self.string("another node"))
                    if known is None
                    else struct.pack("<BI", 11, known)
                )
            if not -(2**63) <= value < 2**63:
                return struct.pack("<BI", 4, self.string(str(value)))
            return struct.pack("<Bq", 3, value)
        if isinstance(value, float):
            return struct.pack("<Bd", 5, value)
        if isinstance(value, bytes):
            return struct.pack("<BI", 7, len(value)) + value
        if kind.__name__ in KINDS and hasattr(value, "children"):
            return struct.pack("<BI", 11, self.node(value))
        if isinstance(value, tuple) and hasattr(value, "_fields"):
            return self.record(kind.__name__, value._asdict())
        if isinstance(value, tuple | list):
            return struct.pack("<BI", 8, len(value)) + b"".join(map(self.value, value))
        if isinstance(value, set | frozenset):
            return struct.pack("<BI", 9, len(value)) + b"".join(sorted(map(self.value, value)))
        if isinstance(value, Mapping):
            return struct.pack("<BI", 10, len(value)) + b"".join(
                self.value(k) + self.value(v) for k, v in value.items()
            )
        return self.other(value, kind)

    def other(self, value: Any, kind: type) -> bytes:  # noqa: PLR0911
        if isinstance(value, Answers):
            return struct.pack("<BI", 13, len(value.given)) + b"".join(
                self.value(a) + self.value(r) for a, r in value.given
            )
        if isinstance(value, datetime | date):
            return self.record(
                "datetime" if isinstance(value, datetime) else "date", {"iso": value.isoformat()}
            )
        if isinstance(value, timedelta):
            return self.record("timedelta", {"seconds": value.total_seconds()})
        if isinstance(value, timezone | Decimal):
            return self.record(kind.__name__, {"text": str(value)})
        if is_dataclass(value):
            # A capture's own steps are what the tree was made of, not a part of the page.
            held = {f.name: getattr(value, f.name) for f in fields(value) if f.name != "steps"}
            if (
                kind.__name__ == "Cell"
            ):  # told apart by identity: equal cells side by side are one cell or two
                held["id"] = self.__dict__.setdefault("cells", {}).setdefault(
                    id(value), len(self.__dict__["cells"])
                )
            return self.record(kind.__name__, held)
        if hasattr(kind, "model_fields"):
            return self.record(
                kind.__name__, {name: getattr(value, name) for name in kind.model_fields}
            )
        if kind.__name__ == "Pattern":
            return self.record("Pattern", {"pattern": value.pattern, "flags": value.flags})
        if kind.__name__ == "Match":
            return self.record(
                "Match",
                {
                    "spans": [value.span(i) for i in range(1 + value.re.groups)],
                    "string": value.string,
                },
            )
        if callable(value):
            return self.record("function", {"name": getattr(value, "__qualname__", kind.__name__)})
        if kind.__module__.startswith("hearth.") and hasattr(value, "__dict__"):
            return self.record(
                kind.__name__, {k: v for k, v in vars(value).items() if not k.startswith("_")}
            )
        raise Unrecordable(f"{kind.__module__}.{kind.__qualname__}")

    def record(self, name: str, held: Mapping[str, Any]) -> bytes:
        parts = [struct.pack("<BII", 12, self.string(name), len(held))]
        # `Panels.bodies`, also handed on alone: its order comes in part from a set of addresses
        # (`_drop_empty_controls`), another one
        # on each run. Python only looks up in it, so it is written in page order.
        by_page = lambda body: self.nodes.get(body[0], NONE)  # noqa: E731
        held = {
            k: dict(sorted(v.items(), key=by_page))
            if k in {"bodies", "named"} and isinstance(v, Mapping)
            else v
            for k, v in held.items()
        }
        parts += [struct.pack("<I", self.string(k)) + self.value(v) for k, v in held.items()]
        return b"".join(parts)

    def bytes(self) -> bytes:
        texts = [t.encode("utf-8", "surrogatepass") for t in self.strings]
        return b"".join(
            [
                b"HRB1",
                struct.pack("<III", len(texts), len(self.rows), len(self.cases)),
                struct.pack(f"<{len(texts)}I", *map(len, texts)),
                *texts,
                *self.rows,
                *self.cases,
            ]
        )
