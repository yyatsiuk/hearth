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


@dataclass(frozen=True)
class LoaderIssue:
    path: Path
    line: int
    function: str
    message: str
    alias: bool = False

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.function}: {self.message}"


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


def _scopes(
    node: ast.AST, checking: set[str], scope: str = "top", owner: str = ""
) -> Iterator[tuple[ast.AST, str, str]]:
    yield node, scope, owner
    if isinstance(node, ast.If):
        condition = ast.unparse(node.test)
        guard = None
        if condition in checking:
            guard = "typing"
        elif condition == "__name__ == '__main__'":
            guard = "main"
        if guard:
            yield from _scopes(node.test, checking, scope, owner)
            for child in node.body:
                yield from _scopes(
                    child, checking, guard if scope == "top" or guard == "typing" else scope, owner
                )
            for child in node.orelse:
                yield from _scopes(child, checking, scope, owner)
            return
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
        # Defaults, bases and decorators execute in the enclosing scope.
        name = "<lambda>" if isinstance(node, ast.Lambda) else node.name
        qualified = f"{owner}.{name}" if owner else name
        body = node.body if isinstance(node.body, list) else [node.body]
        inner = "nested" if scope == "top" and not isinstance(node, ast.ClassDef) else scope
        for child in ast.iter_child_nodes(node):
            if child in body:
                yield from _scopes(child, checking, inner, qualified)
            else:
                yield from _scopes(child, checking, scope, owner)
        return
    for child in ast.iter_child_nodes(node):
        yield from _scopes(child, checking, scope, owner)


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


def _loader_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        return f"{node.value.id}.{node.attr}"
    return ""


def _loaded_name(call: ast.Call, constants: Mapping[str, str], *, builtin: bool) -> str | None:
    target = _literal(_argument(call, 0, "name"), constants)
    if builtin:
        level = _argument(call, 4, "level")
        if level is not None and not (isinstance(level, ast.Constant) and level.value == 0):
            return None  # A relative __import__ can take its package from arbitrary globals.
    if target and target.startswith("."):
        parent = _literal(_argument(call, 1, "package"), constants)
        return resolve_name(target, parent) if parent and not builtin else None
    return target


def _constants(tree: ast.Module, package: str) -> dict[str, str]:
    # Only a name with one unambiguous binding can stand in for a string literal.
    values = {"__package__": package}
    bindings: dict[str, int] = defaultdict(int)
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            bindings[node.id] += 1
        elif isinstance(node, ast.arg):
            bindings[node.arg] += 1
        elif isinstance(node, ast.alias):
            bindings[node.asname or node.name.split(".")[0]] += 1
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bindings[node.name] += 1
    if bindings["__package__"]:
        del values["__package__"]
    for stmt in tree.body:
        if isinstance(stmt, (ast.Assign, ast.AnnAssign)):
            targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
            for target in targets:
                if isinstance(target, ast.Name) and bindings[target.id] == 1:
                    value = _literal(stmt.value, {})
                    if value is not None:
                        values[target.id] = value
    return values


def imports(paths: Mapping[str, Path]) -> Iterator[Edge | LoaderIssue]:
    for name, path in paths.items():
        package = name if path.name == "__init__.py" else name.rpartition(".")[0]
        tree = ast.parse(path.read_text(encoding="utf-8"))
        builtins = _aliases(tree, "builtins", "__import__") | {"__import__"}
        loaders = _aliases(tree, "importlib", "import_module") | builtins
        checking = _aliases(tree, "typing", "TYPE_CHECKING")
        constants = _constants(tree, package)
        calls = {node.func for node in ast.walk(tree) if isinstance(node, ast.Call)}
        for node, scope, owner in _scopes(tree, checking):
            if isinstance(node, ast.Call) and (loader := _loader_name(node.func)) in loaders:
                target = _loaded_name(node, constants, builtin=loader in builtins)
                if target is None:
                    yield LoaderIssue(
                        path, node.lineno, owner, f"unresolved import: {ast.unparse(node)}"
                    )
                elif target in paths or offer_module(target):
                    arg = _argument(node, 0, "name")
                    registration = (
                        name == "hearth.registry"
                        and isinstance(arg, ast.Name)
                        and arg.id == "REGISTRATION"
                        and loader not in builtins
                    )
                    yield Edge(name, target, path, node.lineno, scope, registration)
            elif node not in calls and (loader := _loader_name(node)) in loaders:
                yield LoaderIssue(path, node.lineno, owner, f"loader alias: {loader}", alias=True)
            else:
                for target in _targets(node, package, paths):
                    if target in paths or offer_module(target):
                        yield Edge(name, target, path, node.lineno, scope)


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
