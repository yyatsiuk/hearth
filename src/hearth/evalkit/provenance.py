"""Completed engine runs carry an output inventory; scored external files cannot ratchet."""

import hashlib
from pathlib import Path
from typing import Literal

from hearth.evalkit.cases import Case
from hearth.models import Frozen


class RunManifest(Frozen):
    producer: Literal["hearth.evalkit.run"] = "hearth.evalkit.run"
    version: Literal[1] = 1
    mode: Literal["offline", "live"]
    label: str
    cases: tuple[Case, ...]
    outputs: dict[str, str]
    reused_blocked: tuple[str, ...] = ()


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def finish_run(
    directory: Path,
    cases: tuple[Case, ...],
    *,
    offline: bool,
    label: str,
    reused_blocked: tuple[str, ...] = (),
) -> None:
    outputs = {
        f"{case.id}.{suffix}": _digest(directory / "outputs" / f"{case.id}.{suffix}")
        for case in cases
        for suffix in ("md", "json")
    }
    manifest = RunManifest(
        mode="offline" if offline else "live",
        label=label,
        cases=cases,
        outputs=outputs,
        reused_blocked=reused_blocked,
    )
    (directory / "run.json").write_text(
        manifest.model_dump_json(indent=2) + "\n", encoding="utf-8", newline="\n"
    )


def verify_run(directory: Path, cases: tuple[Case, ...]) -> RunManifest:
    path = directory / "run.json"
    if not directory.is_dir() or not path.is_file():
        raise ValueError("Acceptance requires a completed directory produced by hearth eval run")
    manifest = RunManifest.model_validate_json(path.read_text(encoding="utf-8"))
    captured = {case.id: case.url for case in manifest.cases}
    if len(captured) != len(manifest.cases) or captured != {case.id: case.url for case in cases}:
        raise ValueError("Run provenance does not cover every current case and URL")
    expected = {f"{case.id}.{suffix}" for case in cases for suffix in ("md", "json")}
    if set(manifest.outputs) != expected:
        raise ValueError("Run provenance has an incomplete output inventory")
    for name, digest in manifest.outputs.items():
        output = directory / "outputs" / name
        if not output.is_file() or _digest(output) != digest:
            raise ValueError(f"Run output is missing or modified: {name}")
    return manifest
