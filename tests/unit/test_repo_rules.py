"""The hard rules in AGENTS.md that a machine can check.

A rule in prose is followed until someone, or some agent, has not read it. These fail the
build instead.
"""

import ast
import re
import subprocess
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# Rule 1 (honest automation): the stealth and CAPTCHA-solver family.
# Rule 6 (permissive dependencies): packages under GPL, AGPL or LGPL that once looked useful.
FORBIDDEN_PACKAGES = {
    "playwright-stealth": "stealth patches",
    "patchright": "stealth patches",
    "undetected-chromedriver": "stealth patches",
    "undetected-playwright": "stealth patches",
    "nodriver": "stealth patches",
    "selenium-stealth": "stealth patches",
    "curl-cffi": "TLS impersonation",
    "cloudscraper": "challenge bypass",
    "2captcha-python": "CAPTCHA solving",
    "anticaptchaofficial": "CAPTCHA solving",
    "capsolver": "CAPTCHA solving",
    "pymupdf": "AGPL-3.0",
    "pymupdf4llm": "AGPL-3.0",
}
FORBIDDEN_MODULES = {
    "playwright_stealth",
    "patchright",
    "undetected_chromedriver",
    "undetected_playwright",
    "nodriver",
    "selenium_stealth",
    "curl_cffi",
    "cloudscraper",
    "twocaptcha",
    "anticaptchaofficial",
    "capsolver",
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
    assert not found, f"Forbidden dependencies (see AGENTS.md hard rules 1 and 6): {found}"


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
    assert not offenders, f"Forbidden imports (see AGENTS.md hard rules 1 and 6): {offenders}"


def test_no_personal_paths_in_tracked_files() -> None:
    # Rule 5: a home directory in a doc, a fixture or a test names a person and their machine.
    listing = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=False)
    if listing.returncode:
        return  # not a git checkout (an sdist); nothing to list
    home = re.compile(rb"/(?:Users|home)/(?!runner/|me/|you/|user/|example/)[A-Za-z0-9._-]+/")
    offenders = []
    for name in listing.stdout.decode().split("\0"):
        path = ROOT / name
        if not name or name == "uv.lock" or not path.is_file():
            continue
        match = home.search(path.read_bytes())
        if match:
            offenders.append(f"{name}: {match.group(0).decode(errors='replace')}")
    assert not offenders, f"Personal paths in tracked files (AGENTS.md hard rule 5): {offenders}"
