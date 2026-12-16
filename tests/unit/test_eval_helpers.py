"""Helpers under `evals/` stay in step with the `hearth` code they wrap.

Before the type gate covered `evals/`, a patch target or an override copied from an older
signature failed only when someone ran the helper. Two kinds of drift bit us:
a `patch("hearth...")` string that no longer names an attribute, and a subclass of a
`hearth` class whose override cannot accept the base method's call. The gate now reports
the second kind; a patch string is only text to it, so both stay pinned here.

The offers registration order lives here too: it once came from a set difference, so it
changed on every run unless PYTHONHASHSEED was fixed.
"""

import ast
import importlib
import inspect
import json
import subprocess
import sys
from pathlib import Path

from evals.ranking import official

ROOT = Path(__file__).resolve().parents[2]
_PATCHERS = {"patch", "setattr"}


def _resolve(path: str) -> object:
    """The attribute a dotted path names: the longest importable prefix, then getattr."""
    parts = path.split(".")
    for cut in range(len(parts), 0, -1):
        try:
            target: object = importlib.import_module(".".join(parts[:cut]))
        except ModuleNotFoundError:
            continue
        for name in parts[cut:]:
            target = getattr(target, name)
        return target
    raise ModuleNotFoundError(path)


def unresolved_patch_targets(root: Path) -> list[str]:
    """`file:line path` for each string passed to patch( or setattr( that does not resolve."""
    problems = []
    for source in sorted(root.rglob("*.py")):
        for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
            if not (isinstance(node, ast.Call) and node.args):
                continue
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            first = node.args[0]
            if not (name in _PATCHERS and isinstance(first, ast.Constant)):
                continue
            if not (isinstance(first.value, str) and first.value.startswith("hearth.")):
                continue
            try:
                _resolve(first.value)
            except (ImportError, AttributeError):
                problems.append(f"{source.relative_to(root)}:{node.lineno} {first.value}")
    return problems


def _accepts(base: inspect.Signature, override: ast.arguments) -> list[str]:
    """Base parameters the override cannot receive as the base method is called."""
    positional = [a.arg for a in (*override.posonlyargs, *override.args)][1:]
    keyword_only = {a.arg for a in override.kwonlyargs}
    missing = []
    for index, param in enumerate(list(base.parameters.values())[1:]):
        by_position = param.kind in (param.POSITIONAL_ONLY, param.POSITIONAL_OR_KEYWORD)
        if param.kind is param.VAR_POSITIONAL:
            if override.vararg is None:
                missing.append(param.name)
        elif param.kind is param.VAR_KEYWORD:
            if override.kwarg is None:
                missing.append(param.name)
        elif by_position and param.kind is param.POSITIONAL_OR_KEYWORD:
            fits = index < len(positional) and positional[index] == param.name
            if not (fits or (override.vararg and override.kwarg)):
                missing.append(param.name)
        elif by_position:
            if not (index < len(positional) or override.vararg):
                missing.append(param.name)
        elif not (param.name in keyword_only or param.name in positional or override.kwarg):
            missing.append(param.name)
    return missing


def incompatible_overrides(root: Path) -> list[str]:
    """`file:line Class.method: parameters` for overrides of `hearth` methods that drop some."""
    problems = []
    for source in sorted(root.rglob("*.py")):
        tree = ast.parse(source.read_text(encoding="utf-8"))
        imported = {
            (alias.asname or alias.name): f"{node.module}.{alias.name}"
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("hearth")
            for alias in node.names
        }
        for cls in (n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)):
            for base_node in cls.bases:
                if not (isinstance(base_node, ast.Name) and base_node.id in imported):
                    continue
                base = _resolve(imported[base_node.id])
                for method in cls.body:
                    if not isinstance(method, ast.FunctionDef | ast.AsyncFunctionDef):
                        continue
                    if method.name == "__init__":  # a constructor is not called through the base
                        continue
                    original = getattr(base, method.name, None)
                    if not callable(original):
                        continue
                    missing = _accepts(inspect.signature(original), method.args)
                    if missing:
                        where = f"{source.relative_to(root)}:{method.lineno}"
                        problems.append(f"{where} {cls.name}.{method.name}: {missing}")
    return problems


def test_eval_patch_targets_resolve() -> None:
    assert unresolved_patch_targets(ROOT / "evals") == []


def test_eval_overrides_accept_the_base_call() -> None:
    assert incompatible_overrides(ROOT / "evals") == []


def test_scan_flags_a_missing_patch_target_and_a_short_override(tmp_path: Path) -> None:
    (tmp_path / "bad.py").write_text(
        "from unittest.mock import patch\n"
        "from hearth.search.backend import SearxngBackend\n"
        "with patch('hearth.cli.no_such_name', 1): pass\n"
        "with patch('hearth.daemon.one_shot.reply_once', 1): pass\n"
        "class Old(SearxngBackend):\n"
        "    async def ask(self, query, options, engines, on_answer=None):\n"
        "        return ()\n"
        "class Fine(SearxngBackend):\n"
        "    async def ask(self, *args, **kwargs):\n"
        "        return ()\n",
        encoding="utf-8",
    )
    assert unresolved_patch_targets(tmp_path) == ["bad.py:3 hearth.cli.no_such_name"]
    [problem] = incompatible_overrides(tmp_path)
    assert problem.startswith("bad.py:6 Old.ask:")
    assert "disabled" in problem and "deadline" in problem


async def test_official_replay_takes_its_engines_from_the_capture(tmp_path: Path) -> None:
    """A capture taken with the default engines names them itself; nothing asks SearXNG."""
    query = "zoneinfo time zone support"
    page = {"url": "https://docs.example.org/zoneinfo.html", "title": "zoneinfo", "snippet": query}
    capture = {
        "q": query,
        "options": {},
        "requested": ["one", "two"],
        "engines": {"one": {"results": [page]}, "two": {"error": "ReadTimeout"}},
    }
    (tmp_path / "case.json").write_text(json.dumps(capture), encoding="utf-8")
    case = {"id": "case", "query": query, "pages": ["docs.example.org/zoneinfo.html"]}
    output = tmp_path / "panel.json"

    await official.run([case], tmp_path, output, None)

    replayed = json.loads(output.read_text(encoding="utf-8"))["case"]
    assert replayed["rank"] == 1
    assert replayed["forms"] == [query]
    assert replayed["text"].endswith("Engine health: one: ok; two: unresponsive (ReadTimeout)")


def test_hidden_offers_register_in_the_same_order_for_every_hash_seed() -> None:
    code = (
        "from hearth.offers.cli_offers import offers_app\n"
        "print([c.name for c in offers_app.registered_commands if c.hidden])"
    )
    orders = {
        subprocess.run(
            [sys.executable, "-c", code],
            env={"PYTHONHASHSEED": seed, "PATH": ""},
            capture_output=True,
            text=True,
            check=True,
            cwd=ROOT,
            encoding="utf-8",
        ).stdout
        for seed in ("1", "2", "3", "4")
    }
    assert len(orders) == 1, orders
