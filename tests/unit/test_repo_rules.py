"""The hard rules in AGENTS.md that a machine can check.

A rule in prose is followed until someone, or some agent, has not read it. These fail the
build instead.
"""

import ast
import hashlib
import re
import subprocess
import tomllib
from concurrent.futures import ThreadPoolExecutor
from functools import cache
from importlib import metadata
from pathlib import Path

import pytest
import yaml
from packaging.licenses import InvalidLicenseExpression, canonicalize_license_expression
from packaging.markers import Marker
from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parents[2]

# Rule 6 (permissive dependencies): packages under GPL, AGPL or LGPL that once looked
# useful. Licences as GitHub reported them on 2026-11-17. Permissive packages for reading
# behind bot protection (patchright, curl_cffi and the like) are allowed.
FORBIDDEN_PACKAGES = {
    "undetected-chromedriver": "GPL-3.0",
    "nodriver": "AGPL-3.0",
    "pymupdf": "AGPL-3.0",
    "pymupdf4llm": "AGPL-3.0",
}
FORBIDDEN_MODULES = {
    "undetected_chromedriver",
    "nodriver",
    "fitz",
    "pymupdf",
    "pymupdf4llm",
}


def _normal(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def test_no_forbidden_package_is_declared_or_locked() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    declared = [*project["project"]["dependencies"]]
    for group in project.get("dependency-groups", {}).values():
        declared += [item for item in group if isinstance(item, str)]
    names = {_normal(re.split(r"[\s<>=!~\[;]", item, maxsplit=1)[0]) for item in declared}
    locked = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    names |= {_normal(package["name"]) for package in locked.get("package", [])}
    found = {name: FORBIDDEN_PACKAGES[name] for name in names & FORBIDDEN_PACKAGES.keys()}
    assert not found, f"Forbidden dependencies (see AGENTS.md hard rule 6): {found}"


def _runtime_packages() -> dict[str, metadata.Distribution]:
    """Follow installed requirements, including platform markers and requested extras."""
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    installed = {_normal(dist.name): dist for dist in metadata.distributions()}
    roots = [Requirement(raw) for raw in project["dependencies"]]
    for group in project.get("optional-dependencies", {}).values():
        roots.extend(req for req in map(Requirement, group) if _normal(req.name) in installed)

    packages: dict[str, metadata.Distribution] = {}
    seen: set[tuple[str, str]] = set()
    pending = [(req, "") for req in roots]
    while pending:
        req, parent_extra = pending.pop()
        if req.marker and not req.marker.evaluate({"extra": parent_extra}):
            continue
        name = _normal(req.name)
        assert name in installed, f"Runtime dependency is not installed: {name}"
        packages[name] = dist = installed[name]
        for extra in {"", *req.extras}:
            if (name, extra) not in seen:
                seen.add((name, extra))
                pending.extend((Requirement(raw), extra) for raw in dist.requires or ())
    return packages


_ALLOWED_LICENSES = {
    "Apache-2.0",
    "BSD-2-Clause",
    "BSD-3-Clause",
    "ISC",
    "MIT",
    "MIT-0",
    "MIT-CMU",
    "PSF-2.0",
    "Unlicense",
}


def _declared_license(dist: metadata.Distribution) -> str:
    """Prefer SPDX. Resolve legacy declarations narrowly when a wheel has no expression."""
    fields = dist.metadata
    if expression := fields.get("License-Expression"):
        return expression
    legacy = (fields.get("License") or "").strip()
    name = _normal(dist.name)
    if name == "pypdfium2" and legacy == "BSD-3-Clause, Apache-2.0, dependency licenses":
        # The Python package's two licences. Its wheel carries separate PDFium notices.
        return "BSD-3-Clause AND Apache-2.0"
    if legacy.startswith("The MIT License (MIT)\n"):
        # Some wheels put the full MIT grant in License. Reject changed or additional terms.
        digest = hashlib.sha256(" ".join(legacy.split()).encode()).hexdigest()
        if digest == "fccf79a3f07fc23d45da8789b0234e7d9438171a6c1a5fb943b6c1892173a4d8":
            return "MIT"
    if legacy:
        return {"PSF": "PSF-2.0", "PSFL": "PSF-2.0", "ISC License": "ISC"}.get(legacy, legacy)
    classifiers = [c for c in fields.get_all("Classifier", []) if c.startswith("License ::")]
    if classifiers == ["License :: OSI Approved :: MIT License"]:
        return "MIT"
    # Cobble's classifier doesn't specify the BSD variant. Its metadata's licence section does.
    if (
        name == "cobble"
        and classifiers == ["License :: OSI Approved :: BSD License"]
        and (fields.get("Description") or "")
        .rstrip()
        .endswith("`2-Clause BSD <http://opensource.org/licenses/BSD-2-Clause>`_")
    ):
        return "BSD-2-Clause"
    # Colorama (installed on Windows only) has the classifier alone. Its licence file is the
    # three-clause BSD text: it names no endorsement without permission. Reject any change.
    if name == "colorama" and classifiers == ["License :: OSI Approved :: BSD License"]:
        for file in dist.files or []:
            if file.name == "LICENSE.txt":
                text = " ".join(file.read_text(encoding="utf-8").split())
                if hashlib.sha256(text.encode()).hexdigest() == _COLORAMA_LICENSE_SHA256:
                    return "BSD-3-Clause"
    return ", ".join(classifiers)


# The text in colorama 0.4.6's source tree and in its wheel (sha256 4f1d9991...), whitespace folded.
_COLORAMA_LICENSE_SHA256 = "9384ef020bec4dca54f36ac8b293a41d0ff2ec0df4140b649d90edaa7bc242a5"


def test_installed_runtime_dependency_licenses_are_allowed() -> None:
    offenders = {}
    for name, dist in _runtime_packages().items():
        declared = _declared_license(dist)
        try:
            expression = canonicalize_license_expression(declared)
        except InvalidLicenseExpression:
            offenders[name] = (
                declared.splitlines()[0][:160] if declared else "missing licence metadata"
            )
            continue
        allowed = _ALLOWED_LICENSES | ({"MPL-2.0"} if name == "certifi" else set())
        if set(re.findall(r"[^()\s]+", expression)) - {"AND", "OR"} - allowed:
            offenders[name] = declared
    assert not offenders, f"Unapproved runtime dependency licences: {offenders}"


@pytest.mark.slow
def test_no_forbidden_module_is_imported() -> None:
    offenders = []
    for folder in ("src", "tests", "evals"):
        for path in (ROOT / folder).rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                modules = (
                    [alias.name for alias in node.names]
                    if isinstance(node, ast.Import)
                    else [node.module or ""]
                    if isinstance(node, ast.ImportFrom)
                    else []
                )
                offenders += [
                    f"{path.relative_to(ROOT)}: {module}"
                    for module in modules
                    if module.split(".")[0] in FORBIDDEN_MODULES
                ]
    assert not offenders, f"Forbidden imports (see AGENTS.md hard rule 6): {offenders}"


# Libraries that exist on some operating systems only. `hearth.system` is the one package
# that may import them, so everything else runs on macOS, Linux and Windows alike.
_PLATFORM_ONLY_MODULES = {
    "fcntl",
    "pwd",
    "grp",
    "resource",
    "termios",
    "msvcrt",
    "winreg",
    "_winapi",
}
_SOURCE = ROOT / "src" / "hearth"


def _platform_imports(source: str) -> list[int]:
    lines = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            modules = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and not node.level:
            modules = [node.module or ""]
        else:
            continue
        if any(module.split(".")[0] in _PLATFORM_ONLY_MODULES for module in modules):
            lines.append(node.lineno)
    return sorted(lines)


def _production_files() -> list[Path]:
    return sorted(
        path for path in _SOURCE.rglob("*.py") if path.relative_to(_SOURCE).parts[0] != "system"
    )


def test_only_the_system_package_imports_platform_only_libraries() -> None:
    offenders = [
        f"{path.relative_to(ROOT)}:{line}"
        for path in _production_files()
        for line in _platform_imports(path.read_text(encoding="utf-8"))
    ]
    assert not offenders, (
        f"Move these into hearth/system (it is the only home of them): {offenders}"
    )


def test_the_platform_import_rule_catches_a_planted_import() -> None:
    planted = (
        "import os\n\ndef f():\n    import fcntl\n\nfrom msvcrt import locking\nimport os.path\n"
    )
    assert _platform_imports(planted) == [4, 6]
    assert _platform_imports("from . import pwd\nimport hashlib\n") == []


_MODE = re.compile(r"[rwaxbt+]+")


def _literal(node: ast.expr | None) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _keyword(call: ast.Call, name: str) -> ast.expr | None:
    return next((keyword.value for keyword in call.keywords if keyword.arg == name), None)


def _is_text_open(call: ast.Call, *, mode_at: int) -> bool:
    """`open`, or `Path.open`, in text mode. A call that can't be a file open is not one."""
    mode = _keyword(call, "mode")
    if mode is None and len(call.args) > mode_at:
        mode = call.args[mode_at]
    if mode is None:
        # Path.open() takes no position for a file name; the builtin always has one.
        return mode_at == 0 or bool(call.args)
    text = _literal(mode)
    # A mode held in a variable can't be judged here, so it is not flagged.
    return text is not None and "b" not in text and _MODE.fullmatch(text) is not None


def _unnamed_encodings(source: str) -> list[int]:
    """Lines where text is read or written without saying how it is encoded.

    Without `encoding`, Windows uses the ANSI code page (cp1252 on most machines), so the
    same file reads differently there. `zipfile`, `tarfile` and `Directory.open` take no
    such argument and are not matched: an `.open` call counts only when its first argument
    is a mode string or it has none.
    """
    lines = []
    for node in ast.walk(ast.parse(source)):
        if (
            not isinstance(node, ast.Call)
            or any(k.arg is None for k in node.keywords)
            or any(isinstance(a, ast.Starred) for a in node.args)
        ):
            continue
        if _keyword(node, "encoding") is not None:
            continue
        function = node.func
        if isinstance(function, ast.Name) and function.id == "open":
            unnamed = len(node.args) < 4 and _is_text_open(node, mode_at=1)
        elif isinstance(function, ast.Attribute) and function.attr == "open":
            first = node.args[0] if node.args else None
            plausible = first is None or (
                _literal(first) is not None and _MODE.fullmatch(_literal(first) or "") is not None
            )
            unnamed = len(node.args) < 3 and plausible and _is_text_open(node, mode_at=0)
        elif isinstance(function, ast.Attribute) and function.attr == "read_text":
            unnamed = not node.args
        elif isinstance(function, ast.Attribute) and function.attr == "write_text":
            unnamed = len(node.args) < 2
        else:
            text = _keyword(node, "text") or _keyword(node, "universal_newlines")
            unnamed = isinstance(text, ast.Constant) and text.value is True
        if unnamed:
            lines.append(node.lineno)
    return sorted(lines)


def test_every_text_read_and_write_names_its_encoding() -> None:
    offenders = [
        f"{path.relative_to(ROOT)}:{line}"
        for folder in (_SOURCE, ROOT / "scripts", ROOT / "tests")
        for path in sorted(folder.rglob("*.py"))
        for line in _unnamed_encodings(path.read_text(encoding="utf-8"))
    ]
    assert not offenders, (
        f'Add encoding="utf-8" (Windows defaults to its ANSI code page): {offenders}'
    )


def test_private_folders_take_their_mode_from_the_system_package() -> None:
    # The connected browser does not run on Windows.
    offenders = [
        str(path.relative_to(ROOT))
        for path in _production_files()
        if path.relative_to(_SOURCE).parts[0] not in {"system", "connected_browser"}
        and "mode=0o700" in path.read_text(encoding="utf-8")
    ]
    assert not offenders, f"Use hearth.system.files.private_mode: {offenders}"


def test_the_encoding_rule_catches_planted_text_access_and_spares_the_rest() -> None:
    planted = "\n".join(
        [
            "from pathlib import Path",  # 1
            "p = Path('x')",  # 2
            "p.read_text()",  # 3
            "p.write_text('a')",  # 4
            "open('f')",  # 5
            "open('f', 'w')",  # 6
            "p.open()",  # 7
            "p.open('r')",  # 8
            "subprocess.run(['x'], text=True)",  # 9
            "subprocess.Popen(['x'], universal_newlines=True)",  # 10
            "p.read_text(errors='replace')",  # 11
            "open('f', mode='a')",  # 12
        ]
    )
    assert _unnamed_encodings(planted) == [3, 4, 5, 6, 7, 8, 9, 10, 11, 12]
    spared = "\n".join(
        [
            "p.read_text(encoding='utf-8')",
            "p.read_text('utf-8')",
            "p.write_text('a', 'utf-8')",
            "p.write_text('a', encoding='utf-8', newline='\\n')",
            "open('f', 'rb')",
            "open('f', 'w', encoding='utf-8')",
            "open('f', 'w', -1, 'utf-8')",
            "p.open('rb')",
            "p.open('w', encoding='utf-8')",
            "archive.open('member.txt')",
            "archive.open(name)",
            "directory.open(name, flags, 0o600)",
            "tarfile.open(path, 'r:gz')",
            "subprocess.run(['x'], capture_output=True)",
            "subprocess.run(['x'], text=True, encoding='utf-8')",
            "os.open(path, flags)",
            "open(path, mode)",
            "p.write_text(*args)",
        ]
    )
    assert _unnamed_encodings(spared) == []


_HEX_TOKEN = re.compile(r"(?<![0-9a-zA-Z])[0-9a-fA-F]{7,40}(?![0-9a-zA-Z])")
_APOS = "['\u2019]"
# Private paths and internal workflow phrases removed for public release.
# "the owner's browser" / "the owner's Chrome" is hearth's runtime phrase for the user's
# connected Chrome, so that use is allowed.
FORBIDDEN_PHRASES = (
    ("maintainer decision", re.compile(r"\bmaintainer decision\b", re.IGNORECASE)),
    (
        "private workflow wording",
        re.compile(
            rf"\b(?:(?:the )?owner{_APOS}s reviewer|maintainer{_APOS}s final review"
            rf"|reviewer{_APOS}s final run|integration owner{_APOS}s)\b",
            re.IGNORECASE,
        ),
    ),
    ("this worktree", re.compile(r"\bthis worktree\b", re.IGNORECASE)),
    (
        "private research path",
        re.compile(r"\.hearth[/\\]research\b|\bcars-plan\b", re.IGNORECASE),
    ),
    ("private program folder", re.compile(r"\bprogram-2026-11-26\b", re.IGNORECASE)),
)
_WORKTREE = re.compile(r"\bworktree\b", re.IGNORECASE)
_PUBLIC_WORDING = re.compile(
    r"\b(?:"
    r"before this (?:change|release)|until 2026-11-(?:26|30)|older checkouts"
    r"|code from before 2026-11-30|user-requested pause|against main['\u2019]s client"
    r"|sessions? from before|this release['\u2019]s|the (?:old|earlier) README"
    r"|took (?:the|a) (?:live |working )?install down|Hearth problems"
    r"|checks run on the separate checkout|open-session upgrade in scratch"
    r"|ledger questions?|dogfood tasks|private agent search log|the [r]eviewer agreed"
    r"|the November eight-item finding|after integrating the latest main branch"
    r"|signed-in owner|an owner who wants agents|before this round"
    r"|Chrome Web Store distribution|out[/\\]shipping"
    r"|predates? this repository|older than the public repository['\u2019]s first commit"
    r")\b".replace(" ", r"\s+"),
    re.IGNORECASE,
)
_REPO_PR_OR_ISSUE = re.compile(
    r"(?:github\.com/)?yyatsiuk/hearth/(?:pull|issues)/|\bPR #[0-9]+\b",
    re.IGNORECASE,
)


def _tracked_files(*, include_locks: bool = False) -> list[tuple[str, Path]] | None:
    """Tracked files (excluding lockfiles by default), or None outside a git checkout."""
    listing = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=False)
    if listing.returncode:
        return None
    files: list[tuple[str, Path]] = []
    for name in listing.stdout.decode().split("\0"):
        if not name or (not include_locks and name.endswith(".lock")):
            continue
        path = ROOT / name
        if path.is_file():
            files.append((name, path))
    # Six tests read every tracked file. A file read is slow on Windows (virus scanning), so
    # read each once, many at a time, and keep it.
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(_bytes, (path for _, path in files)))
    return files


@cache
def _bytes(path: Path) -> bytes:
    return path.read_bytes()


def _read_tracked_text(path: Path) -> str | None:
    """UTF-8 text of a tracked file, or None for binary files."""
    data = _bytes(path)
    if b"\x00" in data[:8192]:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def test_no_personal_paths_in_tracked_files() -> None:
    # Rule 5: a home directory in a doc, a fixture or a test names a person and their machine.
    tracked = _tracked_files()
    if tracked is None:
        return  # not a git checkout (an sdist); nothing to list
    home = re.compile(rb"/(?:Users|home)/(?!runner/|me/|you/|user/|example/)[A-Za-z0-9._-]+/")
    offenders = []
    for name, path in tracked:
        match = home.search(_bytes(path))
        if match:
            offenders.append(f"{name}: {match.group(0).decode(errors='replace')}")
    assert not offenders, f"Personal paths in tracked files (AGENTS.md hard rule 5): {offenders}"


# A decimal fraction in a model weight can be 17 characters long, including its
# exponent marker. Match the complete number before looking for delimited VINs.
_VIN_TOKEN = re.compile(
    rb"(?<![a-z0-9])(?:[0-9]+\.[0-9]+(?:e[+-]?[0-9]+)?|"
    rb"([a-hj-npr-z0-9]{8}[0-9x][a-hj-npr-z0-9]{8}))(?![a-z0-9])",
    re.I,
)
_INVENTED_SERIALS = {"ZZ0001", "ZZ0002", "ZZ0003", "ZZ0004"}
# These older fixtures have an invented manufacturer as well as an invented serial.
_TEST_SERIALS = {"000310", "000320", "000330", "000341", "000350", "000360", "000371"}


def _private_vin_offsets(data: bytes) -> list[int]:
    from hearth.offers.cars.vin import check_digit  # noqa: PLC0415

    offsets = []
    for match in _VIN_TOKEN.finditer(data):
        if match[1] is None:
            continue
        vin = match[1].decode("ascii").upper()
        if vin[-6:] in _INVENTED_SERIALS or (
            vin.startswith("000TEST") and vin[-6:] in _TEST_SERIALS
        ):
            continue
        if vin[8] == check_digit(vin):
            offsets.append(match.start())
    return offsets


@pytest.mark.slow
def test_only_invented_vins_in_tracked_files() -> None:
    tracked = _tracked_files(include_locks=True)
    if tracked is None:
        pytest.skip("not a git checkout")
    findings = []
    for name, path in tracked:
        if _private_vin_offsets(name.encode()):
            findings.append("VIN in a tracked pathname (redacted)")
            continue
        data = _bytes(path)
        for offset in _private_vin_offsets(data):
            line = data.count(b"\n", 0, offset) + 1
            findings.append(f"{name}:{line}")
    assert not findings, f"Valid VIN outside the invented serials: {findings}"


@pytest.mark.slow
def test_no_repo_commits_in_tracked_files() -> None:
    # A one-commit public repository has no prior history, so named commits break.
    tracked = _tracked_files()
    if tracked is None:
        pytest.skip("not a git checkout")
    occurrences: dict[str, list[str]] = {}
    for name, path in tracked:
        text = _read_tracked_text(path)
        if text is None:
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            for match in _HEX_TOKEN.finditer(line):
                occurrences.setdefault(match.group(0).lower(), []).append(f"{name}:{lineno}")
    if not occurrences:
        return
    tokens = list(occurrences)
    checked = subprocess.run(
        ["git", "cat-file", "--batch-check"],
        cwd=ROOT,
        input=("\n".join(tokens) + "\n").encode("ascii"),
        capture_output=True,
        check=True,
    )
    offenders = [
        f"{location} ({token})"
        for token, line in zip(tokens, checked.stdout.decode().splitlines(), strict=True)
        if len(parts := line.split()) >= 2 and parts[1] == "commit"
        for location in occurrences[token]
    ]
    assert not offenders, f"Repository commit IDs in tracked files: {sorted(offenders)}"


@pytest.mark.slow
def test_no_private_paths_or_inside_wording_in_tracked_files() -> None:
    tracked = _tracked_files()
    if tracked is None:
        pytest.skip("not a git checkout")
    # Compare names, not resolved paths: resolving thousands of files is slow on Windows.
    self_name = Path(__file__).resolve().relative_to(ROOT.resolve()).as_posix()
    # Every pattern matches within one line, so a match in the whole text must precede any
    # line that matches: files without one skip the line-by-line scan.
    any_phrase = re.compile(
        "|".join(f"(?:{pattern.pattern})" for _, pattern in FORBIDDEN_PHRASES), re.IGNORECASE
    )
    offenders = []
    for name, path in tracked:
        if name == self_name:
            continue
        text = _read_tracked_text(path)
        if text is None:
            continue
        if path.suffix in {".md", ".py", ".yml", ".yaml"}:
            # Keep line numbers when a sentence spans wrapped prose or adjacent comments.
            prose = re.sub(r"\n[ \t]*(?:#[ \t]+)?", "\n", text)
            for match in _PUBLIC_WORDING.finditer(prose):
                line = prose.count("\n", 0, match.start()) + 1
                offenders.append(f"{name}:{line}: {' '.join(match.group().split())}")
        worktree = name.startswith(("docs/evals/", "evals/cars/"))
        if not any_phrase.search(text) and not (worktree and _WORKTREE.search(text)):
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            for label, pattern in FORBIDDEN_PHRASES:
                if pattern.search(line):
                    offenders.append(f"{name}:{lineno}: {label}")
            if worktree and _WORKTREE.search(line):
                offenders.append(f"{name}:{lineno}: worktree")
    assert not offenders, f"Private paths or internal wording in tracked files: {offenders}"


@pytest.mark.slow
def test_no_repo_pr_or_issue_refs_in_tracked_files() -> None:
    # Pull requests and prior issues do not exist in a fresh one-commit public repository.
    tracked = _tracked_files()
    if tracked is None:
        pytest.skip("not a git checkout")
    self_path = Path(__file__).resolve()
    offenders = []
    for name, path in tracked:
        if path.resolve() == self_path:
            continue
        text = _read_tracked_text(path)
        if text is None:
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            for match in _REPO_PR_OR_ISSUE.finditer(line):
                offenders.append(f"{name}:{lineno}: {match.group(0)}")
    assert not offenders, f"Repository PR or issue references in tracked files: {offenders}"


def test_ci_runs_the_frozen_install_on_a_supported_platform() -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    runner = workflow["jobs"]["check"]["runs-on"]
    platform = {"macos": "darwin", "ubuntu": "linux", "windows": "win32"}[runner.split("-", 1)[0]]
    required = project["tool"]["uv"]["required-environments"]
    assert any(
        Marker(marker).evaluate({"sys_platform": platform, "platform_machine": arch})
        for marker in required
        for arch in ("arm64", "x86_64")
    ), f"{runner} is outside the platforms required by the lock"


# A citation of the design: "DESIGN.md section 5, One budget", "[DESIGN.md](DESIGN.md) section
# 10, Evidence for a question", "DESIGN.md#live-offers". Comment lines are joined first, so a
# citation broken across lines is still read. A title starts with a capital or a backtick and
# runs to the next `,`, `.`, `;`, `:` or `)`; ", and a test" after a number is prose.
_DESIGN_CITE = re.compile(
    r"DESIGN\.md`?(?:\]\([^)]*DESIGN\.md\))?,?\s+(?:section\s+)?(\d{1,2})\b"
    r"((?:,\s*[A-Z`][^,.;:)\"\n]*)*)"
)
_DESIGN_ANCHOR = re.compile(r"DESIGN\.md#([a-z0-9-]+)")


def _design_headings(text: str) -> tuple[dict[int, set[str]], set[str]]:
    """Each top-level section's subsection titles, and every heading's GitHub anchor."""
    sections: dict[int, set[str]] = {}
    anchors: set[str] = set()
    current = 0
    for line in text.splitlines():
        heading = re.match(r"(#{2,6})\s+(.+?)\s*$", line)
        if not heading:
            continue
        title = heading.group(2)
        anchors.add(re.sub(r"[^\w\- ]", "", title.lower()).replace(" ", "-"))
        if len(heading.group(1)) == 2:
            number = re.match(r"(\d+)\.", title)
            current = int(number.group(1)) if number else 0
            sections.setdefault(current, set())
        else:
            sections.setdefault(current, set()).add(title)
    return sections, anchors


def test_every_cited_design_heading_exists() -> None:
    design = ROOT / "docs/DESIGN.md"
    sections, anchors = _design_headings(design.read_text(encoding="utf-8"))
    sources = [
        path
        for folder in ("src", "tests", "evals", "docs")
        for path in (ROOT / folder).rglob("*")
        if path.suffix in {".py", ".md", ".txt", ".toml", ".yaml", ".yml"}
        and path not in {design, Path(__file__).resolve()}
    ] + list(ROOT.glob("*.md"))
    broken = []
    for path in sorted(sources):
        text = re.sub(r"\n\s*(?:#|//)?\s*", " ", path.read_text(encoding="utf-8"))
        name = path.relative_to(ROOT)
        for match in _DESIGN_CITE.finditer(text):
            number = int(match.group(1))
            titles = [part.strip() for part in match.group(2).split(",") if part.strip()]
            if number not in sections:
                broken.append(f"{name}: section {number}")
            broken += [
                f"{name}: section {number}, {t}"
                for t in titles
                if t not in sections.get(number, set())
            ]
        broken += [f"{name}: #{a}" for a in _DESIGN_ANCHOR.findall(text) if a not in anchors]
    assert not broken, f"Citations of docs/DESIGN.md with no such heading: {sorted(set(broken))}"
