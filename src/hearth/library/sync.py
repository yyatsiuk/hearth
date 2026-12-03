"""Plan which docs to mirror for a project: its direct dependencies at their locked versions."""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

from hearth.config import Settings
from hearth.config.private_files import private_directory, write_private_text
from hearth.engine.direct.client import DirectClient
from hearth.library.lockfiles import (
    Dependency,
    docs_candidates,
    docs_from_registry,
    project_dependencies,
    registry_url,
)
from hearth.policy.gate import PolicyGate


@dataclass(frozen=True, slots=True)
class Plan:
    dependency: Dependency
    roots: tuple[tuple[str, bool], ...]  # candidate docs roots, most specific first; pinned?


async def plan(project: Path, settings: Settings) -> list[Plan]:
    """Registry lookups go through the same admission, pacing and private-address checks."""
    plans = []
    async with DirectClient(PolicyGate(settings)) as direct:
        for dependency in project_dependencies(project):
            fixed = docs_candidates(dependency)
            if fixed:
                plans.append(Plan(dependency, (fixed,)))
                continue
            url = registry_url(dependency)
            roots: list[tuple[str, bool]] = []
            if url:
                resource = await direct.fetch(url, timeout=15)
                if resource.status == 200:
                    roots = docs_from_registry(dependency, json.loads(resource.body))
            plans.append(Plan(dependency, tuple(roots)))
    return plans


def record(library: Path, project: Path, chosen: Sequence[tuple[Dependency, str, bool]]) -> Path:
    """Which mirrors serve which project, so the guide can point an agent at its versions."""
    pins = library / "pins"
    private_directory(pins)
    key = hashlib.sha256(str(project.resolve()).encode()).hexdigest()[:12]
    path = pins / f"{key}.json"
    write_private_text(
        path,
        json.dumps(
            {
                "project": str(project.resolve()),
                "synced_at": time.time(),
                "packages": [
                    {**asdict(dependency), "docs": url, "pinned": pinned}
                    for dependency, url, pinned in chosen
                ],
            },
            indent=2,
        ),
    )
    return path


def render_plan(plans: Sequence[Plan], project: Path) -> str:
    folder = project.resolve()
    if not plans:
        return (
            f"No direct dependencies found in {folder}. Looked for uv.lock, "
            "requirements*.txt, package-lock.json, Cargo.lock and go.mod there; pass the "
            "project folder that holds the lockfile."
        )
    lines = [f"{len(plans)} direct dependencies in {folder}:"]
    for item in plans:
        dep = item.dependency
        root = item.roots[0] if item.roots else None
        target = f"{root[0]} ({'pinned' if root[1] else 'latest docs'})" if root else "no docs URL"
        lines.append(f"- {dep.ecosystem} {dep.name} {dep.version}: {target}")
    return "\n".join(lines)
