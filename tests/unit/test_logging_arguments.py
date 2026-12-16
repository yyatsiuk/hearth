"""Check daemon logging templates and interpolation arguments in each lexical scope.

What this guard does not see
----------------------------
A wrapper function around a logger, getattr(log, "info")(...), the contents of *args,
an object's __str__ returning an address, or ordinary attribute values such as page.text.
exc_info= needs no rule because the formatter writes exception classes and frames only.
"""

import ast
from collections.abc import Iterator
from pathlib import Path

import pytest

pytestmark = pytest.mark.slow


LEVELS = {"debug", "info", "warning", "warn", "error", "exception", "critical", "fatal", "log"}
ROOT = Path(__file__).resolve().parents[2] / "src/hearth"
_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)
_DETAILS = {"args", "__cause__", "__context__"}


def _nodes(scope: ast.AST) -> Iterator[ast.AST]:
    for child in ast.iter_child_nodes(scope):
        yield child
        if not isinstance(child, _SCOPES):
            yield from _nodes(child)


def _get_logger(value: ast.AST) -> bool:
    return (
        isinstance(value, ast.Call)
        and isinstance(value.func, ast.Attribute)
        and value.func.attr == "getLogger"
    )


def _logger_call(call: ast.Call, aliases: set[str]) -> bool:
    fn = call.func
    if not isinstance(fn, ast.Attribute) or fn.attr not in LEVELS:
        return False
    receiver = fn.value
    if isinstance(receiver, (ast.Name, ast.Attribute)):
        name = receiver.id if isinstance(receiver, ast.Name) else receiver.attr
        return name in aliases or name.lower().strip("_") in {"log", "logger", "logging"}
    return _get_logger(receiver)


def _exception_result(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "exception"
    )


def _contains_exception(node: ast.AST, names: set[str]) -> bool:
    if isinstance(node, ast.Name):
        return node.id in names
    if isinstance(node, ast.Attribute):
        # An exception class name and internal fields such as error.route are safe.
        if (
            node.attr == "__name__"
            and isinstance(node.value, ast.Call)
            and isinstance(node.value.func, ast.Name)
            and node.value.func.id == "type"
        ):
            return False
        if isinstance(node.value, ast.Name) and node.value.id in names:
            return node.attr in _DETAILS
    return _exception_result(node) or any(
        _contains_exception(child, names) for child in ast.iter_child_nodes(node)
    )


def _bindings(nodes: list[ast.AST], inherited: set[str]) -> set[str]:
    names = inherited.difference(n.arg for n in nodes if isinstance(n, ast.arg))
    names.update(n.name for n in nodes if isinstance(n, ast.ExceptHandler) and n.name)
    for n in nodes:
        if (
            isinstance(n, ast.Call)
            and isinstance(n.func, ast.Name)
            and n.func.id == "isinstance"
            and len(n.args) == 2
            and isinstance(n.args[0], ast.Name)
            and ast.unparse(n.args[1]).endswith(("Exception", "Error", "Failed"))
        ):
            names.add(n.args[0].id)
    for n in nodes:
        if isinstance(n, (ast.Assign, ast.AnnAssign, ast.NamedExpr)) and n.value is not None:
            value = n.value
            targets = n.targets if isinstance(n, ast.Assign) else [n.target]
            rendered = isinstance(value, ast.JoinedStr) or (
                isinstance(value, ast.Call)
                and isinstance(value.func, ast.Name)
                and value.func.id in {"str", "repr"}
            )
            detail = value.value if isinstance(value, ast.Subscript) else value
            detail_field = isinstance(detail, ast.Attribute) and detail.attr in _DETAILS
            if _exception_result(value) or (
                (rendered or detail_field) and _contains_exception(value, names)
            ):
                names.update(t.id for t in targets if isinstance(t, ast.Name))
    return names


def _unsafe(call: ast.Call, bindings: set[str]) -> bool:
    args = (
        call.args[1:]
        if isinstance(call.func, ast.Attribute) and call.func.attr == "log"
        else call.args
    )
    message = args[0] if args else next((k.value for k in call.keywords if k.arg == "msg"), None)
    if not (
        isinstance(message, ast.Dict)
        or (isinstance(message, ast.Constant) and isinstance(message.value, str))
    ):
        return True
    values = [*args, *(kw.value for kw in call.keywords if kw.arg != "exc_info")]
    return any(
        _contains_exception(value, bindings)
        or any(isinstance(n, ast.JoinedStr) for n in ast.walk(value))
        for value in values
    )


def inspect_file(path: Path) -> tuple[int, list[str]]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    aliases = {
        t.id
        for n in _nodes(tree)
        if isinstance(n, (ast.Assign, ast.AnnAssign))
        and n.value is not None
        and _get_logger(n.value)
        for t in (n.targets if isinstance(n, ast.Assign) else [n.target])
        if isinstance(t, ast.Name)
    }
    count = 0
    violations = []
    pending: list[tuple[ast.AST, set[str]]] = [(tree, set())]
    while pending:
        scope, inherited = pending.pop()
        nodes = list(_nodes(scope))
        bindings = _bindings(nodes, inherited)
        pending.extend((child, bindings) for child in nodes if isinstance(child, _SCOPES))
        for n in nodes:
            if isinstance(n, ast.Call) and _logger_call(n, aliases):
                count += 1
                if _unsafe(n, bindings):
                    violations.append(f"{path}:{n.lineno}: {ast.unparse(n)}")
    return count, violations


def test_no_raw_exceptions_or_fstrings_in_log_arguments() -> None:
    # cli/ writes to the command-line client's terminal.
    # mcp/ writes to the separate stdio client's stderr.
    results = [
        inspect_file(p)
        for p in ROOT.rglob("*.py")
        if p.relative_to(ROOT).parts[0] not in {"cli", "mcp"}
    ]
    problems = [item for _, found in results for item in found]
    count = sum(count for count, _ in results)
    assert not problems, f"{count} calls checked, {len(problems)} violations:\n" + "\n".join(
        problems
    )
