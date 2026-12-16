"""A project's direct dependencies at their locked versions, from the lockfiles it already has."""

from __future__ import annotations

import json
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

Ecosystem = Literal["pypi", "npm", "crates", "go"]
_REQUIREMENT = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?\s*==\s*([^\s;#]+)")
_GO_REQUIRE = re.compile(r"^\s*(?:require\s+)?([\w.~/-]+\.[\w.~/-]+)\s+(v[\w.+-]+)\s*(//.*)?$")


@dataclass(frozen=True, slots=True)
class Dependency:
    ecosystem: Ecosystem
    name: str
    version: str


def _normal(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _toml(path: Path) -> dict[str, Any]:
    return tomllib.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def _uv(project: Path) -> list[Dependency]:
    packages = _toml(project / "uv.lock").get("package", [])
    versions = {_normal(p["name"]): p.get("version", "") for p in packages}
    root = next(
        (p for p in packages if set(p.get("source", {})) & {"editable", "virtual"}),
        None,
    )
    if root is None:
        return []
    names = [d["name"] for d in root.get("dependencies", [])]
    for group in root.get("dev-dependencies", {}).values():
        names += [d["name"] for d in group]
    return [
        Dependency("pypi", name, versions[_normal(name)])
        for name in dict.fromkeys(names)
        if versions.get(_normal(name))
    ]


def _requirements(project: Path) -> list[Dependency]:
    found = []
    for path in sorted(project.glob("requirements*.txt")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if match := _REQUIREMENT.match(line):
                found.append(Dependency("pypi", match.group(1), match.group(2)))
    return found


def _npm(project: Path) -> list[Dependency]:
    manifest, lock = project / "package.json", project / "package-lock.json"
    if not manifest.is_file() or not lock.is_file():
        return []
    declared = json.loads(manifest.read_text(encoding="utf-8"))
    names = [*declared.get("dependencies", {}), *declared.get("devDependencies", {})]
    locked = json.loads(lock.read_text(encoding="utf-8")).get("packages", {})
    return [
        Dependency("npm", name, locked[f"node_modules/{name}"]["version"])
        for name in dict.fromkeys(names)
        if locked.get(f"node_modules/{name}", {}).get("version")
    ]


def _cargo(project: Path) -> list[Dependency]:
    manifest = _toml(project / "Cargo.toml")
    names = [*manifest.get("dependencies", {}), *manifest.get("dev-dependencies", {})]
    versions: dict[str, str] = {}
    for package in _toml(project / "Cargo.lock").get("package", []):
        versions.setdefault(package["name"], package.get("version", ""))
    return [Dependency("crates", name, versions[name]) for name in names if versions.get(name)]


def _go(project: Path) -> list[Dependency]:
    path = project / "go.mod"
    if not path.is_file():
        return []
    found = []
    for line in path.read_text(encoding="utf-8").splitlines():
        match = _GO_REQUIRE.match(line)
        if match and "indirect" not in (match.group(3) or ""):
            found.append(Dependency("go", match.group(1), match.group(2)))
    return found


def project_dependencies(project: Path) -> list[Dependency]:
    """Direct dependencies only: transitive ones are rarely what an agent needs docs for."""
    found = [*(_uv(project) or _requirements(project)), *_npm(project), *_cargo(project)]
    return [*found, *_go(project)]


def docs_candidates(dependency: Dependency) -> tuple[str, bool] | None:
    """Docs root URLs that need no registry lookup, and whether they are version-pinned."""
    if dependency.ecosystem == "crates":
        crate = dependency.name.replace("-", "_")
        return f"https://docs.rs/{dependency.name}/{dependency.version}/{crate}/", True
    if dependency.ecosystem == "go":
        return f"https://pkg.go.dev/{dependency.name}@{dependency.version}", True
    return None


def docs_from_registry(dependency: Dependency, payload: dict[str, Any]) -> list[tuple[str, bool]]:
    """Docs roots from PyPI or npm metadata, most specific first, each marked if pinned.

    Read the Docs serves releases under their version slug; when a project names its slugs
    differently (`v1.2.3`), the unpinned root that follows is the fallback.
    """
    if dependency.ecosystem == "pypi":
        info = payload.get("info", {})
        urls = {key.lower(): value for key, value in (info.get("project_urls") or {}).items()}
        url = next(
            (urls[key] for key in urls if "doc" in key),
            urls.get("homepage") or info.get("home_page") or "",
        )
    else:
        url = str(payload.get("homepage") or "").split("#")[0]
    if not url.startswith(("https://", "http://")):
        return []
    if re.search(r"/[a-z]{2}(-[a-z]+)?/(latest|stable)/", url):
        # Read the Docs layout, including custom domains such as docs.pytest.org.
        return [
            *(
                (re.sub(r"/(latest|stable)/", f"/{slug}/", url, count=1), True)
                for slug in (dependency.version, f"v{dependency.version}")
            ),
            (url, False),
        ]
    parts = urlsplit(url)
    if (parts.hostname or "").endswith((".readthedocs.io", ".readthedocs.org")) and parts.path in {
        "",
        "/",
    }:
        base = f"{parts.scheme}://{parts.hostname}/en/"
        return [
            *((f"{base}{slug}/", True) for slug in (dependency.version, f"v{dependency.version}")),
            (url, False),
        ]
    return [(url, False)]


def registry_url(dependency: Dependency) -> str | None:
    if dependency.ecosystem == "pypi":
        return f"https://pypi.org/pypi/{dependency.name}/{dependency.version}/json"
    if dependency.ecosystem == "npm":
        return f"https://registry.npmjs.org/{dependency.name}/{dependency.version}"
    return None
