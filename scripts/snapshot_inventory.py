"""Classify files from a pristine archive and audit the edition after rendering it."""

from __future__ import annotations

import ast
import posixpath
import re
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass
from hashlib import sha256
from importlib.util import resolve_name
from pathlib import Path, PurePosixPath
from urllib.parse import unquote

from snapshot_passages import travel_reports


def _files(root: Path) -> Iterator[str]:
    for path in root.rglob("*"):
        if path.is_symlink() or path.is_file():
            yield path.relative_to(root).as_posix()


def _manifest(path: Path, files: frozenset[str]) -> frozenset[str]:
    result: set[str] = set()
    for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line or line.startswith("#"):
            continue
        name, _, reason = line.partition(" | ")
        if not reason.strip() or name not in files or name in result:
            raise ValueError(f"{path.name}:{line_no}: invalid, absent or duplicate path: {line}")
        result.add(name)
    return frozenset(result)


def _literal(node: ast.AST) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    raise ValueError(f"Expected a literal name at line {getattr(node, 'lineno', '?')}")


def _source(root: Path, name: str) -> ast.Module:
    return ast.parse((root / name).read_text(encoding="utf-8"), filename=name)


@dataclass(frozen=True)
class _Modules:
    packages: tuple[str, ...]
    modules: tuple[str, ...]
    prefix: str

    @classmethod
    def read(cls, root: Path) -> _Modules:
        # Use the selected commit, including in an unsynced environment. Do not import its code.
        fields = {
            n.targets[0].id: n.value
            for n in _source(root, "src/hearth/registry.py").body
            if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name)
        }
        groups = []
        for key in ("OFFER_PACKAGES", "OFFER_MODULES"):
            seq = fields[key]
            if not isinstance(seq, ast.Tuple) or not seq.elts:
                raise ValueError(f"Expected a nonempty tuple for {key} in the archived registry")
            groups.append(tuple(_literal(v) for v in seq.elts))
        return cls(groups[0], groups[1], _literal(fields["OFFER_MODULE_PREFIX"]))

    def matches(self, module: str) -> bool:
        return (
            module in self.modules
            or module.startswith(self.prefix)
            or any(module == pkg or module.startswith(pkg + ".") for pkg in self.packages)
        )

    def owns(self, name: str) -> bool:
        path = PurePosixPath(name)
        if name.startswith("src/"):
            rel = path.relative_to("src")
            if path.suffix == ".py" and self.matches(".".join(rel.with_suffix("").parts)):
                return True
            return any(name.startswith("src/" + p.replace(".", "/") + "/") for p in self.packages)
        families = tuple(p.removeprefix("hearth.").replace(".", "/") for p in self.packages)
        for parent in ("tests/unit/", "tests/browser/", "evals/"):
            if name.startswith(parent):
                rest = name.removeprefix(parent)
                if any(rest.startswith(family + "/") for family in families):
                    return True
                if parent.startswith("tests/") and "/" not in rest:
                    return any(
                        path.stem == "test_" + f or path.stem.startswith(f"test_{f}_")
                        for f in families
                    )
        return False


def _call_name(node: ast.Call) -> str:
    if isinstance(node.func, ast.Name):
        return node.func.id
    return node.func.attr if isinstance(node.func, ast.Attribute) else ""


def _external_data(root: Path, files: frozenset[str], removed: frozenset[str]) -> set[str]:
    """A package may read a root-level resource shared with another reader."""
    candidates = {
        f for f in files - removed if f.startswith("src/") and not f.endswith((".py", ".md"))
    }
    by_name = {PurePosixPath(f).name for f in candidates}
    kept_reads: set[str] = set()
    removed_reads: set[str] = set()
    for name in files:
        if not name.startswith("src/") or not name.endswith(".py"):
            continue
        reads = removed_reads if name in removed else kept_reads
        for node in ast.walk(_source(root, name)):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and node.value in by_name
            ):
                reads.add(node.value)
    return {f for f in candidates if PurePosixPath(f).name in removed_reads - kept_reads}


def _registered_names(tree: ast.Module) -> Iterator[str]:
    for assignment in tree.body:
        if (
            isinstance(assignment, ast.Assign)
            and isinstance(assignment.targets[0], ast.Name)
            and assignment.targets[0].id == "_OFFER_HELP"
            and isinstance(assignment.value, ast.Dict)
        ):
            # Bound subcommands with distinct selectors can be cited without the parent group.
            for key in assignment.value.keys:
                if key is not None and "_" in (name := _literal(key)):
                    yield name
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if _call_name(node) in {"CliCommand", "CliGroup"}:
            yield _literal(node.args[0])
        if _call_name(node) == "RegisteredTool":
            for keyword in node.keywords:
                if keyword.arg == "name":
                    yield _literal(keyword.value)
                if keyword.arg == "calls":
                    if not isinstance(keyword.value, ast.Dict):
                        raise ValueError("Expected a dictionary of registered tool aliases")
                    yield from (_literal(k) for k in keyword.value.keys if k is not None)


def _settings(tree: ast.Module) -> set[str]:
    return {
        node.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "settings"
    }


def _vocabulary(root: Path, removed: frozenset[str]) -> tuple[set[str], set[str]]:
    commands: set[str] = set()
    settings: set[str] = set()
    for name in removed:
        if name.startswith("src/") and name.endswith(".py"):
            tree = _source(root, name)
            commands.update(_registered_names(tree))
            settings.update(_settings(tree))
    if not commands:
        raise ValueError("No command or tool registrations found in the archived modules")
    # Some settings used by these modules also govern ordinary reads. Only a field naming
    # the registered surface is exclusive; other shared settings remain available.
    fields = {
        n.target.id
        for cls in _source(root, "src/hearth/config.py").body
        if isinstance(cls, ast.ClassDef) and cls.name == "Settings"
        for n in cls.body
        if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name)
    }
    exclusive = {s for s in settings & fields if set(s.split("_")) & commands}
    return commands, exclusive


def _imported(node: ast.AST, package: str) -> Iterator[str]:
    if isinstance(node, ast.Import):
        yield from (alias.name for alias in node.names)
    elif isinstance(node, ast.ImportFrom):
        base = "." * node.level + (node.module or "")
        if node.level and package:
            base = resolve_name(base, package)
        yield base
        yield from (base + "." + alias.name for alias in node.names)
    elif (
        isinstance(node, ast.Call)
        and _call_name(node) in {"__import__", "import_module"}
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and isinstance(node.args[0].value, str)
    ):
        name = node.args[0].value
        if name.startswith(".") and _call_name(node) == "import_module":
            anchor = next((k.value for k in node.keywords if k.arg == "package"), None)
            if len(node.args) > 1:
                anchor = node.args[1]
            if isinstance(anchor, ast.Constant) and isinstance(anchor.value, str):
                package = anchor.value
            if package:
                name = resolve_name(name, package)
        yield name


def _surface_pattern(names: set[str], settings: set[str]) -> re.Pattern[str]:
    names_re = "(?:" + "|".join(re.escape(n) for n in sorted(names)) + ")"
    contexts = (
        rf"\bhearth\s+{names_re}\b|\bmcp__\w+__{names_re}\b",
        rf"`{names_re}`|\b{names_re}\s+(?:MCP\s+)?(?:tool|command)\b",
        rf"\b(?:tool|command|MCP)\s+{names_re}\b",
        rf"""\b(?:call_tool|get_tool|invoke_tool|add_tool|reply_once|tool|command)\(\s*["']{names_re}["']""",
        rf"""["'](?:[^"'\n]*/)?hearth["']\s*,\s*["']{names_re}["']""",
        rf"""\binvoke\(\s*[\w.]+\s*,\s*\[\s*["']{names_re}["']""",
        rf"""\b(?:tools|commands)\s*[:=]\s*[\[({{][^\])}}]*?["']{names_re}["']""",
        rf"""(?:["']?\b(?:name|tool|tool_name|expected)["']?\s*[:=]+\s*["']?){names_re}\b""",
    )
    # The bare nouns also occur in natural language and structured product markup.
    selectors = [rf"\b{re.escape(name)}\b" for name in names if "_" in name]
    settings_re = [re.escape(s) for s in settings]
    settings_re += ["".join(w.title() for w in s.split("_")) + "Settings" for s in settings]
    return re.compile("|".join((*contexts, *selectors, *settings_re)), re.IGNORECASE)


# File references in prose, Markdown, HTML and strings. Restrict matches to paths or
# filenames so unrelated uses of common directory names (e.g. "jobs") remain ordinary text.
_PATH = re.compile(r"(?<![\w/%.-])(?:[\w.%~+@-]*/)+[\w.%~+@-]*|(?<![\w.-])[\w-]+\.[\w.-]+")
_URL = re.compile(r"""https?://[^)>"'#?\s]+""")


@dataclass(frozen=True)
class Inventory:
    removed: frozenset[str]
    modules: _Modules
    surface: re.Pattern[str]
    module_names: re.Pattern[str]
    targets: frozenset[str]
    filenames: frozenset[str]
    data_hashes: frozenset[bytes]
    repository: str

    @classmethod
    def from_tree(cls, root: Path, manifest: Path | None = None) -> Inventory:
        files = frozenset(_files(root))
        modules = _Modules.read(root)
        extra = _manifest(manifest or Path(__file__).with_name("snapshot_paths.txt"), files)
        removed = frozenset(f for f in files if modules.owns(f)) | extra | travel_reports(root)
        removed |= _external_data(root, files, removed)
        commands, settings = _vocabulary(root, removed)
        module_names = re.compile(
            r"\b(?:"
            + "|".join(re.escape(v) + r"\b" for v in (*modules.packages, *modules.modules))
            + "|"
            + re.escape(modules.prefix)
            + ")"
        )
        survivors = files - removed
        dirs = {str(p) for f in removed for p in PurePosixPath(f).parents}
        keep_dirs = {str(p) for f in survivors for p in PurePosixPath(f).parents}
        targets = removed | (dirs - keep_dirs)
        # In prose "result.py" can be an arbitrary output. Bare test, report, data and
        # top-level module filenames identify an owned file; nested sources need a path.
        gone = {
            PurePosixPath(f).name
            for f in removed
            if not f.startswith("src/") or not f.endswith(".py") or f.count("/") == 2
        }
        kept = {PurePosixPath(f).name for f in survivors}
        data_hashes = frozenset(
            sha256((root / f).read_bytes()).digest()
            for f in removed
            if f.startswith("src/")
            and not f.endswith((".py", ".md"))
            and not (root / f).is_symlink()
        )
        return cls(
            removed,
            modules,
            _surface_pattern(commands, settings),
            module_names,
            targets,
            frozenset(gone - kept),
            data_hashes,
            tomllib.loads((root / "pyproject.toml").read_text())["project"]["urls"][
                "Repository"
            ].rstrip("/"),
        )

    def remove(self, root: Path) -> None:
        parents: set[Path] = set()
        for name in sorted(self.removed):
            path = root / name
            path.unlink()
            parents.update(path.relative_to(root).parents)
        for rel in sorted(parents, key=lambda p: len(p.parts), reverse=True):
            parent = root / rel
            if parent != root and not any(parent.iterdir()):
                parent.rmdir()

    def _target(self, name: str, raw: str) -> bool:
        raw = unquote(raw).rstrip(".,;/")
        if raw.startswith(self.repository + "/"):
            # Source-host links include the view (blob/tree/raw) and a revision before the path.
            parts = raw.removeprefix(self.repository + "/").split("/", 2)
            return (
                len(parts) == 3 and parts[0] in {"blob", "tree", "raw"} and parts[2] in self.targets
            )
        if not raw or "://" in raw:
            return False
        if raw in self.filenames:
            return True
        candidates = (
            raw.lstrip("/"),
            posixpath.normpath(posixpath.join(posixpath.dirname(name), raw)),
        )
        if any(p in self.targets for p in candidates):
            return True
        # Package sources are also cited relative to src/ and src/hearth/.
        return "/" in raw and any(
            prefix + raw in self.targets for prefix in ("src/", "src/hearth/")
        )

    def _find(self, root: Path, name: str) -> Iterator[str]:
        path = root / name
        if path.is_symlink():
            if self._target(name, path.readlink().as_posix()):
                yield f"{name}: symbolic link to an omitted file"
            return
        data = path.read_bytes()
        if name in self.removed or self.modules.owns(name):
            yield f"{name}: omitted file still present"
        if self.data_hashes and sha256(data).digest() in self.data_hashes:
            yield f"{name}: omitted package data still present"
        contents = data.decode("utf-8", errors="replace")
        if name.endswith(".py"):
            package = name.removeprefix("src/").rpartition("/")[0].replace("/", ".")
            for node in ast.walk(ast.parse(contents, filename=name)):
                for module in _imported(node, package):
                    if self.modules.matches(module):
                        yield f"{name}:{getattr(node, 'lineno', 0)}: import of {module}"
        yield from self._references(name, contents)

    def _references(self, name: str, contents: str) -> Iterator[str]:
        for pattern in (self.surface, self.module_names):
            for hit in pattern.finditer(contents):
                n = contents.count("\n", 0, hit.start()) + 1
                yield f"{name}:{n}: omitted interface {hit[0]!r}"
        for n, line in enumerate(contents.splitlines(), 1):
            paths = {m[0] for m in _URL.finditer(line)} | {m[0] for m in _PATH.finditer(line)}
            for raw in paths:
                if self._target(name, raw):
                    yield f"{name}:{n}: reference to omitted path {raw!r}"

    def check(self, root: Path) -> None:
        problems = sorted({p for name in _files(root) for p in self._find(root, name)})
        if problems:
            raise ValueError("Snapshot contains leftovers:\n" + "\n".join(problems))
