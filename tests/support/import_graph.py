"""The Hearth modules explicitly named by each import, without executing the package."""

import ast
from collections import defaultdict
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from importlib.util import resolve_name
from pathlib import Path


@dataclass(frozen=True)
class Edge:
    source: str
    target: str
    path: Path
    line: int
    scope: str
    registration: bool = False

    @property
    def pair(self) -> tuple[str, str]:
        return self.source, self.target

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.source} -> {self.target}"


def modules(root: Path) -> dict[str, Path]:
    paths = {}
    for path in sorted((root / "hearth").rglob("*.py")):
        parts = path.relative_to(root).with_suffix("").parts
        paths[".".join(parts[:-1] if parts[-1] == "__init__" else parts)] = path
    return paths


def _scopes(node: ast.AST, scope: str = "top") -> Iterator[tuple[ast.AST, str]]:
    yield node, scope
    if isinstance(node, ast.If):
        condition = ast.unparse(node.test)
        guarded = {
            "TYPE_CHECKING": "typing",
            "typing.TYPE_CHECKING": "typing",
            "__name__ == '__main__'": "main",
        }.get(condition)
        if guarded:
            for child in node.body:
                yield from _scopes(
                    child, guarded if scope == "top" or guarded == "typing" else scope
                )
            for child in node.orelse:
                yield from _scopes(child, scope)
            return
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)) and scope == "top":
        # Defaults and decorators execute in the enclosing scope.
        body = node.body if isinstance(node.body, list) else [node.body]
        for child in ast.iter_child_nodes(node):
            yield from _scopes(child, "nested" if child in body else scope)
        return
    for child in ast.iter_child_nodes(node):
        yield from _scopes(child, scope)


def _targets(
    node: ast.AST, package: str, paths: Mapping[str, Path], constants: Mapping[str, str]
) -> Iterator[str]:
    if isinstance(node, ast.Import):
        yield from (alias.name for alias in node.names)
    elif isinstance(node, ast.ImportFrom):
        base = resolve_name("." * node.level + (node.module or ""), package)
        # A named child module is the target. A name defined by the module targets its owner.
        yield from dict.fromkeys(
            child if (child := f"{base}.{alias.name}") in paths else base for alias in node.names
        )
    elif isinstance(node, ast.Call) and node.args:
        call = getattr(node.func, "attr", None) or getattr(node.func, "id", None)
        arg = node.args[0]
        if call in {"import_module", "__import__"}:
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                yield arg.value
            elif isinstance(arg, ast.Name) and arg.id in constants:
                yield constants[arg.id]


def imports(paths: Mapping[str, Path]) -> Iterator[Edge]:
    for name, path in paths.items():
        package = name if path.name == "__init__.py" else name.rpartition(".")[0]
        tree = ast.parse(path.read_text(encoding="utf-8"))
        constants = {
            target.id: node.value.value
            for node in tree.body
            if isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
            for target in node.targets
            if isinstance(target, ast.Name)
        }
        for node, scope in _scopes(tree):
            for target in _targets(node, package, paths, constants):
                if target in paths:
                    registration = (
                        name == "hearth.registry"
                        and isinstance(node, ast.Call)
                        and ast.unparse(node.func) == "importlib.import_module"
                        and ast.unparse(node.args[0]) == "REGISTRATION"
                    )
                    yield Edge(name, target, path, node.lineno, scope, registration)


def adjacency(edges: list[Edge]) -> dict[str, set[str]]:
    graph: dict[str, set[str]] = defaultdict(set)
    for edge in edges:
        graph[edge.source].add(edge.target)
    return graph


def reachable(graph: Mapping[str, set[str]], source: str) -> set[str]:
    """Paths of at least one edge, including a return to the source."""
    seen: set[str] = set()
    pending = list(graph.get(source, ()))
    while pending:
        node = pending.pop()
        if node not in seen:
            seen.add(node)
            pending.extend(graph.get(node, ()))
    return seen
