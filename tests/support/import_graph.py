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


def offer_module(name: str) -> bool:
    return (
        name == "hearth.offers"
        or name.startswith("hearth.offers.")
        or name.startswith("hearth.daemon.offer_")
    )


def _aliases(tree: ast.Module, module: str, symbol: str) -> set[str]:
    names = {f"{module}.{symbol}"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(f"{a.asname or module}.{symbol}" for a in node.names if a.name == module)
        elif isinstance(node, ast.ImportFrom) and node.module == module and not node.level:
            names.update(a.asname or symbol for a in node.names if a.name == symbol)
    return names


def _scopes(node: ast.AST, checking: set[str], scope: str = "top") -> Iterator[tuple[ast.AST, str]]:
    yield node, scope
    if isinstance(node, ast.If):
        condition = ast.unparse(node.test)
        guard = None
        if condition in checking:
            guard = "typing"
        elif condition == "__name__ == '__main__'":
            guard = "main"
        if guard:
            for child in node.body:
                yield from _scopes(
                    child, checking, guard if scope == "top" or guard == "typing" else scope
                )
            for child in node.orelse:
                yield from _scopes(child, checking, scope)
            return
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)) and scope == "top":
        # Defaults and decorators execute in the enclosing scope.
        body = node.body if isinstance(node.body, list) else [node.body]
        for child in ast.iter_child_nodes(node):
            yield from _scopes(child, checking, "nested" if child in body else scope)
        return
    for child in ast.iter_child_nodes(node):
        yield from _scopes(child, checking, scope)


def _argument(call: ast.Call, index: int, name: str) -> ast.expr | None:
    if len(call.args) > index:
        return call.args[index]
    return next((k.value for k in call.keywords if k.arg == name), None)


def _literal(node: ast.expr | None, constants: Mapping[str, str]) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return constants.get(node.id) if isinstance(node, ast.Name) else None


def _targets(
    node: ast.AST,
    package: str,
    paths: Mapping[str, Path],
    constants: Mapping[str, str],
    loaders: set[str],
) -> Iterator[str]:
    if isinstance(node, ast.Import):
        yield from (alias.name for alias in node.names)
    elif isinstance(node, ast.ImportFrom):
        base = resolve_name("." * node.level + (node.module or ""), package)
        # A named child module is the target. A name defined by the module targets its owner.
        children = (f"{base}.{alias.name}" for alias in node.names)
        yield from dict.fromkeys(
            child
            if child in paths
            or (child.startswith("hearth.daemon.offer_") and base == "hearth.daemon")
            else base
            for child in children
        )
    elif (
        isinstance(node, ast.Call)
        and isinstance(node.func, (ast.Name, ast.Attribute))
        and ast.unparse(node.func) in loaders
    ):
        target = _literal(_argument(node, 0, "name"), constants)
        if target and target.startswith("."):
            parent = _literal(_argument(node, 1, "package"), constants)
            if parent:
                yield resolve_name(target, parent)
        elif target:
            yield target


def imports(paths: Mapping[str, Path]) -> Iterator[Edge]:
    for name, path in paths.items():
        package = name if path.name == "__init__.py" else name.rpartition(".")[0]
        tree = ast.parse(path.read_text(encoding="utf-8"))
        loaders = _aliases(tree, "importlib", "import_module") | {"__import__"}
        checking = _aliases(tree, "typing", "TYPE_CHECKING")
        constants = {
            target.id: node.value.value
            for node in tree.body
            if isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
            for target in node.targets
            if isinstance(target, ast.Name)
        }
        constants["__package__"] = package
        for node, scope in _scopes(tree, checking):
            for target in _targets(node, package, paths, constants, loaders):
                if target in paths or offer_module(target):
                    arg = _argument(node, 0, "name") if isinstance(node, ast.Call) else None
                    registration = (
                        name == "hearth.registry"
                        and isinstance(arg, ast.Name)
                        and arg.id == "REGISTRATION"
                        and isinstance(node, ast.Call)
                        and ast.unparse(node.func) != "__import__"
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
