"""The hard rules in AGENTS.md that a machine can check.

A rule in prose is followed until someone, or some agent, has not read it. These fail the
build instead.
"""

import ast
import hashlib
import re
import subprocess
import tomllib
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
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())
    declared = [*project["project"]["dependencies"]]
    for group in project.get("dependency-groups", {}).values():
        declared += [item for item in group if isinstance(item, str)]
    names = {_normal(re.split(r"[\s<>=!~\[;]", item, maxsplit=1)[0]) for item in declared}
    locked = tomllib.loads((ROOT / "uv.lock").read_text())
    names |= {_normal(package["name"]) for package in locked.get("package", [])}
    found = {name: FORBIDDEN_PACKAGES[name] for name in names & FORBIDDEN_PACKAGES.keys()}
    assert not found, f"Forbidden dependencies (see AGENTS.md hard rule 6): {found}"


def _runtime_packages() -> dict[str, metadata.Distribution]:
    """Follow installed requirements, including platform markers and requested extras."""
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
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
    return ", ".join(classifiers)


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
    return files


def _read_tracked_text(path: Path) -> str | None:
    """UTF-8 text of a tracked file, or None for binary files."""
    data = path.read_bytes()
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
        match = home.search(path.read_bytes())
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


def test_only_invented_vins_in_tracked_files() -> None:
    tracked = _tracked_files(include_locks=True)
    if tracked is None:
        pytest.skip("not a git checkout")
    findings = []
    for name, path in tracked:
        if _private_vin_offsets(name.encode()):
            findings.append("VIN in a tracked pathname (redacted)")
            continue
        data = path.read_bytes()
        for offset in _private_vin_offsets(data):
            line = data.count(b"\n", 0, offset) + 1
            findings.append(f"{name}:{line}")
    assert not findings, f"Valid VIN outside the invented serials: {findings}"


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


def test_no_private_paths_or_inside_wording_in_tracked_files() -> None:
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
        if path.suffix in {".md", ".py", ".yml", ".yaml"}:
            # Keep line numbers when a sentence spans wrapped prose or adjacent comments.
            prose = re.sub(r"\n[ \t]*(?:#[ \t]+)?", "\n", text)
            for match in _PUBLIC_WORDING.finditer(prose):
                line = prose.count("\n", 0, match.start()) + 1
                offenders.append(f"{name}:{line}: {' '.join(match.group().split())}")
        for lineno, line in enumerate(text.splitlines(), 1):
            for label, pattern in FORBIDDEN_PHRASES:
                if pattern.search(line):
                    offenders.append(f"{name}:{lineno}: {label}")
            if name.startswith(("docs/evals/", "evals/cars/")) and _WORKTREE.search(line):
                offenders.append(f"{name}:{lineno}: worktree")
    assert not offenders, f"Private paths or internal wording in tracked files: {offenders}"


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
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())
    runner = workflow["jobs"]["check"]["runs-on"]
    platform = {"macos": "darwin", "ubuntu": "linux", "windows": "win32"}[runner.split("-", 1)[0]]
    required = project["tool"]["uv"]["required-environments"]
    assert any(
        Marker(marker).evaluate({"sys_platform": platform, "platform_machine": arch})
        for marker in required
        for arch in ("arm64", "x86_64")
    ), f"{runner} is outside the platforms required by the lock"


# The priced-offer kinds (hearth/registry.py). Everything else under src/hearth is the
# core: it imports none of them, and hearth/registry.py loads them by one module name.
OFFER_PACKAGES = (
    "hearth.offers",
    "hearth.offers.availability",
    "hearth.offers.cars",
    "hearth.offers.homes",
    "hearth.offers.jobs",
    "hearth.offers.products",
)
OFFER_MODULES = (
    "hearth.offers",
    "hearth.offers.availability_types",
    "hearth.offers.cli_cars",
    "hearth.offers.cli_offers",
)
OFFER_MODULE_PREFIX = "hearth.daemon.offer_"


def _offer(name: str) -> bool:
    return (
        name in OFFER_MODULES
        or name.startswith(OFFER_MODULE_PREFIX)
        or any(name == package or name.startswith(package + ".") for package in OFFER_PACKAGES)
    )


def _imported(node: ast.AST, package: str) -> list[str]:
    """The modules an import statement or a constant `import_module` call can load."""
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    if isinstance(node, ast.ImportFrom):
        base = node.module or ""
        if node.level:
            parts = package.split(".")
            base = ".".join([*parts[: len(parts) - node.level + 1], *filter(None, [node.module])])
        return [base, *(f"{base}.{alias.name}" for alias in node.names)]
    if (
        isinstance(node, ast.Call)
        and (getattr(node.func, "attr", None) or getattr(node.func, "id", None))
        in {"import_module", "__import__"}
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and isinstance(node.args[0].value, str)
    ):
        return [node.args[0].value]
    return []


def test_the_core_imports_no_offer_module() -> None:
    from hearth import registry  # noqa: PLC0415

    offenders = []
    for path in sorted((ROOT / "src/hearth").rglob("*.py")):
        parts = path.relative_to(ROOT / "src").with_suffix("").parts
        module = ".".join(parts[:-1] if parts[-1] == "__init__" else parts)
        if _offer(module):
            continue
        package = module if path.name == "__init__.py" else module.rpartition(".")[0]
        # Every import: module level, inside functions and under TYPE_CHECKING.
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            offenders += [
                f"{path.relative_to(ROOT)}:{getattr(node, 'lineno', 0)}: {name}"
                for name in _imported(node, package)
                if _offer(name)
            ]
    assert not offenders, f"The core imports offer modules (hearth/registry.py): {offenders}"
    # The loader's one import by name, and its test for an absent package, cover the same side.
    assert registry.offer_module(registry.REGISTRATION)
    assert (registry.OFFER_PACKAGES, registry.OFFER_MODULES, registry.OFFER_MODULE_PREFIX) == (
        OFFER_PACKAGES,
        OFFER_MODULES,
        OFFER_MODULE_PREFIX,
    )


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
