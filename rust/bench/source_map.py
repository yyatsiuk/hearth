"""Which top-level items of hearth a page read can reach, read from the source alone, and which
parcel owns each.

A page read starts at `ROOTS`. Every name a reachable item uses is reachable too. The map gives
each parcel its lines, its regular expressions and the functions other parcels call, so that the
cut can be checked against the code.
"""

from __future__ import annotations

import ast
import pathlib
from collections import defaultdict
from dataclasses import dataclass, field
from functools import cache

from parcels import parcel

SRC = pathlib.Path(__file__).resolve().parents[2] / "src"
ROOTS = (
    ("hearth.engine.document.assemble", "from_snapshot"),
    ("hearth.engine.http_first.extract", "layout_free_snapshot"),
    ("hearth.engine.http_first.extract", "replace_meta"),
    ("hearth.engine.snapshot.page", "decode_snapshot"),
    ("hearth.engine.snapshot.page", "_mark_visible"),
    ("hearth.engine.snapshot.frames", "_attach"),
    ("hearth.engine.snapshot.deferred", "_roots"),
    ("hearth.engine.snapshot.deferred", "_mark_hidden"),
    ("hearth.engine.snapshot.articles", "restore_articles"),
)
# Reached, but not part of the page read: only the one named item is counted.
STOP = (
    "hearth.models",
    "hearth.registry",
    "hearth.reply_memo",
    "hearth.engine.direct.client",
    "hearth.raw_resource",
)

# The switch between Python and Rust: no part of the read itself.
SWITCH = ("hearth.engine.core", "hearth.engine.snapshot.steps")


@dataclass
class Module:
    text: str
    items: dict[str, tuple[ast.stmt, int, int]] = field(default_factory=dict)
    imports: dict[str, tuple[str, str | None]] = field(default_factory=dict)


@dataclass(frozen=True)
class Item:
    key: str  # "hearth.engine.content:content_units"
    start: int
    end: int
    kind: str
    uses: tuple[str, ...]

    @property
    def lines(self) -> int:
        return self.end - self.start + 1


def _scan(module: Module, body: list[ast.stmt]) -> None:
    for node in body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            start = min([node.lineno, *(d.lineno for d in node.decorator_list)])
            module.items[node.name] = (node, start, node.end_lineno or start)
        elif isinstance(node, ast.Assign | ast.AnnAssign):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for name in (n for t in targets for n in ast.walk(t) if isinstance(n, ast.Name)):
                module.items[name.id] = (node, node.lineno, node.end_lineno or node.lineno)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            for alias in node.names:
                module.imports[alias.asname or alias.name] = (node.module, alias.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                name = alias.name if alias.asname else alias.name.split(".")[0]
                module.imports[alias.asname or name] = (name, None)
        elif isinstance(node, ast.If):
            _scan(module, node.body)
            _scan(module, node.orelse)


@cache
def load(name: str) -> Module | None:
    path = SRC / (name.replace(".", "/") + ".py")
    path = path if path.exists() else SRC / name.replace(".", "/") / "__init__.py"
    if not path.exists():
        return None
    module = Module(path.read_text(encoding="utf-8"))
    _scan(module, ast.parse(module.text).body)
    return module


def _uses(name: str, node: ast.stmt) -> set[tuple[str, str | None]]:
    module = load(name)
    assert module
    types = {
        id(inner)
        for outer in ast.walk(node)
        for part in ("annotation", "returns")
        if (note := getattr(outer, part, None)) is not None
        for inner in ast.walk(note)
    }
    found: set[tuple[str, str | None]] = set()
    for item in ast.walk(node):
        if isinstance(item, ast.ImportFrom) and item.module and not item.level:
            found.update((item.module, alias.name) for alias in item.names)
        if id(item) in types and not isinstance(node, ast.ClassDef):
            continue
        if isinstance(item, ast.Name) and isinstance(item.ctx, ast.Load):
            if item.id in module.items:
                found.add((name, item.id))
            elif item.id in module.imports:
                found.add(module.imports[item.id])
        if isinstance(item, ast.Attribute) and isinstance(item.value, ast.Name):
            source, inner = module.imports.get(item.value.id, ("", None))
            full = source if inner is None else f"{source}.{inner}"
            if full.startswith("hearth"):
                found.add((full, item.attr))
    return found


@cache
def items() -> dict[str, Item]:
    done: dict[tuple[str, str], Item | None] = {}
    todo = list(ROOTS)
    while todo:
        name, item = key = todo.pop()
        if key in done:
            continue
        done[key] = None
        module = load(name) if name.startswith("hearth") and name not in SWITCH else None
        if module is None or item is None:
            continue
        if item not in module.items:
            if item in module.imports:
                todo.append(module.imports[item])  # type: ignore[arg-type]
            continue
        node, start, end = module.items[item]
        stop = any(name == s or name.startswith(s + ".") for s in STOP)
        used = set() if stop else _uses(name, node) - {key}
        todo.extend(used)  # type: ignore[arg-type]
        uses = tuple(sorted(f"{m}:{i}" for m, i in used if m.startswith("hearth") and i))
        done[key] = Item(f"{name}:{item}", start, end, type(node).__name__, uses)
    return {
        f"{m}:{i}": made for (m, i), made in sorted(done.items(), key=lambda k: str(k[0])) if made
    }


def lines(keys: set[str]) -> int:
    held = {(k.split(":")[0], n) for k in keys for n in range(items()[k].start, items()[k].end + 1)}
    return len(held)


def callers() -> dict[str, set[str]]:
    """For each item, the parcels other than its own that use it."""
    found: dict[str, set[str]] = defaultdict(set)
    for key, item in items().items():
        for used in item.uses:
            if used in items() and parcel(used) != parcel(key):
                found[used].add(parcel(key))
    return found


# Recorded although only their own module calls them: where a page enters the read.
ENTRANCES = tuple(
    "hearth.engine." + name
    for name in (
        "http_first.extract:_build",
        "snapshot.page:decode_snapshot",
        "snapshot.page:_mark_visible",
        "snapshot.frames:_attach",
        "snapshot.deferred:_roots",
        "snapshot.deferred:_mark_hidden",
        "snapshot.articles:restore_articles",
    )
)


def recorded(names: tuple[str, ...]) -> list[str]:
    """What the bench records for these parcels: the functions, and the classes with methods, that
    another module or another parcel uses."""
    wanted = [key for key in ENTRANCES if parcel(key) in names]
    for key, item in items().items():
        if (
            key in ENTRANCES
            or parcel(key) not in names
            or item.kind not in {"FunctionDef", "ClassDef"}
        ):
            continue
        module = key.split(":")[0]
        outside = any(
            key in other.uses
            and (other.key.split(":")[0] != module or parcel(other.key) != parcel(key))
            for other in items().values()
        )
        if outside or parcel(key) in {"core", "shared"}:
            wanted.append(key)
    # Handed on as a function or a pattern, so there is no answer to compare; `rewrite` is the page
    # hooks, which stay in Python.
    return [
        key
        for key in wanted
        if key.split(":")[1]
        not in {"link_cleaner", "per_reply", "ProductPath", "_compile", "rewrite"}
    ]
