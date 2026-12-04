"""Log messages may interpolate exception class names, never an exception or an f-string."""

import ast
from pathlib import Path

LEVELS = {"debug", "info", "warning", "warn", "error", "exception", "critical", "fatal", "log"}
ROOT = Path(__file__).resolve().parents[2] / "src/hearth"

# _startup_error returns this legacy structured reason if the daemon's stderr is missing.
STARTUP_REPLY = (
    "logging.getLogger(__name__).error("
    "{'operation': 'startup', 'status': 'error', 'reason': str(exc)})"
)


def logger_call(call: ast.Call) -> bool:
    fn = call.func
    if not isinstance(fn, ast.Attribute) or fn.attr not in LEVELS:
        return False
    receiver = fn.value
    if isinstance(receiver, (ast.Name, ast.Attribute)):
        name = receiver.id if isinstance(receiver, ast.Name) else receiver.attr
        return name.lower().strip("_") in {"log", "logger", "logging"}
    return (
        isinstance(receiver, ast.Call)
        and isinstance(receiver.func, ast.Attribute)
        and receiver.func.attr == "getLogger"
    )


def unsafe(value: ast.expr, exceptions: set[str]) -> bool:
    if isinstance(value, ast.JoinedStr):
        return True
    if isinstance(value, ast.Name):
        return value.id in exceptions
    if isinstance(value, ast.Call):
        if isinstance(value.func, ast.Name) and value.func.id == "type":
            return False
        return any(unsafe(arg, exceptions) for arg in value.args)
    if isinstance(value, (ast.List, ast.Tuple, ast.Set)):
        return any(unsafe(arg, exceptions) for arg in value.elts)
    if isinstance(value, ast.Dict):
        return any(unsafe(arg, exceptions) for arg in [*value.keys, *value.values] if arg)
    return any(isinstance(part, ast.JoinedStr) for part in ast.walk(value))


def inspect_file(path: Path) -> tuple[int, list[str]]:
    tree = ast.parse(path.read_text())
    if path.relative_to(ROOT).as_posix() == "daemon/lifecycle.py":
        # This client's update handshake writes to its terminal; _startup_lock is shared.
        tree.body = [
            node
            for node in tree.body
            if not (
                isinstance(node, ast.AsyncFunctionDef)
                and node.name == "_ensure_through_installed_code"
            )
        ]
    bindings = {n.name for n in ast.walk(tree) if isinstance(n, ast.ExceptHandler) and n.name}
    # A task's exception may also have been returned, or narrowed by an isinstance test.
    for n in ast.walk(tree):
        if (
            isinstance(n, ast.NamedExpr)
            and isinstance(n.target, ast.Name)
            and isinstance(n.value, ast.Call)
            and isinstance(n.value.func, ast.Attribute)
            and n.value.func.attr == "exception"
        ):
            bindings.add(n.target.id)
        if (
            isinstance(n, ast.Call)
            and isinstance(n.func, ast.Name)
            and n.func.id == "isinstance"
            and len(n.args) == 2
            and isinstance(n.args[0], ast.Name)
            and ast.unparse(n.args[1]).endswith(("Exception", "Error", "Failed"))
        ):
            bindings.add(n.args[0].id)
    checked = 0
    violations = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Call) and logger_call(n):
            checked += 1
            if path == ROOT / "daemon/__main__.py" and ast.unparse(n) == STARTUP_REPLY:
                continue
            # exc_info is traceback metadata. JsonFormatter selects its frames and class.
            values = [*n.args, *(kw.value for kw in n.keywords if kw.arg != "exc_info")]
            if any(unsafe(value, bindings) for value in values):
                violations.append(f"{path}:{n.lineno}: {ast.unparse(n)}")
    return checked, violations


def test_no_raw_exceptions_or_fstrings_in_log_arguments() -> None:
    results = [
        inspect_file(ROOT / path)
        for path in sorted(p.relative_to(ROOT) for p in ROOT.rglob("*.py"))
        if path.parts[0] not in {"cli", "mcp", "unlock"}
        and path.as_posix() != "connected_browser/native.py"
    ]
    problems = [item for _, found in results for item in found]
    count = sum(count for count, _ in results)
    assert not problems, f"{count} calls checked, {len(problems)} violations:\n" + "\n".join(
        problems
    )
