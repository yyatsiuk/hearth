"""Stable case selection and private, resumable experiment files."""

import hashlib
import json
import os
import random
import stat
from collections import defaultdict
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any, TextIO

type Row = dict[str, Any]
GROUPS = ("wall", "control", "refusal")
CHALLENGES = ("cloudflare_challenge", "datadome", "perimeterx")
CASE_FIELDS = ("id", "url", "host", "group", "source", "protection", "quotes", "needles")


def timed_out(result: Row) -> bool:
    """Recognize both normalized results and Hearth's original failure document."""
    block = result.get("block")
    kind = block.get("kind") if isinstance(block, dict) else None
    return result.get("status") == "timeout" or result.get("kind") == "timeout" or kind == "timeout"


def case_hashes(cases: Sequence[Row]) -> dict[str, str]:
    """Bind identity and scoring evidence without storing private source content."""
    return {
        case["id"]: hashlib.sha256(
            json.dumps(
                {field: case[field] for field in CASE_FIELDS if field in case},
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
                allow_nan=False,
            ).encode("utf-8")
        ).hexdigest()
        for case in cases
    }


def read_manifest(path: Path) -> Row:
    value: object = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("Manifest must be a JSON object")
    manifest: Row = dict(value)
    ids = manifest.get("selected_case_ids")
    if (
        manifest.get("version") not in (1, 2)
        or not isinstance(ids, list)
        or not all(isinstance(case_id, str) for case_id in ids)
        or len(set(ids)) != len(ids)
    ):
        raise ValueError("Manifest requires a supported version and unique selected case ids")
    return manifest


def validate_case_hashes(manifest: Row, cases: dict[str, Row]) -> None:
    ids = manifest["selected_case_ids"]
    if any(case_id not in cases for case_id in ids):
        raise ValueError("Selected case content is missing from the source")
    expected = manifest.get("case_hashes")
    if not isinstance(expected, dict) or expected != case_hashes([cases[i] for i in ids]):
        raise ValueError("Selected case content changed or has no valid fingerprints")


def split_of(host: str) -> str:
    """Preserve the research harness's host-level split exactly."""
    digest = hashlib.sha1(f"40:{host}".encode(), usedforsecurity=False).hexdigest()
    return "dev" if int(digest, 16) % 2 == 0 else "holdout"


def load(path: str | Path) -> dict[str, Row]:
    rows: dict[str, Row] = {}
    with Path(path).open(encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, 1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except ValueError as exc:
                raise ValueError(f"Invalid JSON on line {line_number} of {path}") from exc
            if not isinstance(row, dict) or not isinstance(row.get("id"), str):
                raise ValueError(f"Missing string id on line {line_number} of {path}")
            if row["id"] in rows:
                raise ValueError(f"Duplicate id on line {line_number} of {path}")
            rows[row["id"]] = row
    return rows


def select_cases(  # noqa: PLR0913 - matches the experiment's independent filters
    path: str | Path,
    split: str = "dev",
    max_per_host: int = 5,
    exclude_hosts: Sequence[str] = (),
    *,
    groups: Sequence[str] | str = GROUPS,
    public_only: bool = False,
    challenges_only: bool = False,
    seed: int = 1,
) -> list[Row]:
    """Sample at most five pages per host, independent of input file ordering."""
    if split not in {"dev", "holdout", "all"} or not 1 <= max_per_host <= 5:
        raise ValueError("split must be dev/holdout/all; max_per_host must be 1..5")
    groups = groups.split(",") if isinstance(groups, str) else groups
    if not groups or set(groups) - set(GROUPS):
        raise ValueError("groups must contain wall, control, or refusal")
    excluded = tuple(h.lower().rstrip(".") for h in exclude_hosts)
    by_host: dict[str, list[Row]] = defaultdict(list)
    for case in load(path).values():
        host = case["host"].lower().rstrip(".")
        if _selected(case, split, groups, public_only, challenges_only) and not any(
            host == h or host.endswith("." + h) for h in excluded
        ):
            by_host[host].append(case)
    queues = []
    for host, cases in sorted(by_host.items()):
        rng = random.Random(f"{seed}:{host}")  # noqa: S311 - reproducible sampling, not secrets
        queues.append(
            rng.sample(sorted(cases, key=lambda c: c["id"]), min(max_per_host, len(cases)))
        )
    random.Random(seed).shuffle(queues)  # noqa: S311 - reproducible experiment ordering
    return [case for queue in queues for case in queue]


def _selected(
    case: Row, split: str, groups: Sequence[str], public_only: bool, challenges_only: bool
) -> bool:
    return (
        case["group"] in groups
        and (split == "all" or split_of(case["host"]) == split)
        and (not public_only or case["source"] == "public")
        and (not challenges_only or case["group"] != "wall" or case.get("protection") in CHALLENGES)
    )


@contextmanager
def private_file(path: Path, *, append: bool = False) -> Iterator[TextIO]:
    """Never follow an output symlink or create a world-readable intermediate file."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW
    flags |= os.O_APPEND if append else os.O_EXCL
    fd = os.open(path, flags, 0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("Experiment output must be a regular file")
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "a" if append else "w", encoding="utf-8", closefd=False) as handle:
            yield handle
            handle.flush()
            os.fsync(fd)
    finally:
        os.close(fd)


def append_result(path: Path, row: Row) -> None:
    with private_file(path, append=True) as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")


def prepare_manifest(out: Path, manifest: Row) -> Row:
    """Resume only identical experiments; never silently mix readers or samples."""
    out.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = out / "manifest.json"
    if path.is_symlink():
        raise ValueError("Manifest must not be a symlink")
    if path.exists():
        previous = read_manifest(path)
        if previous.get("version") != 2:
            raise ValueError("Legacy runs have no attempt journal; use a new --out-dir")
        if previous.get("case_hashes") != manifest["case_hashes"]:
            raise ValueError("Selected case content changed; use a new --out-dir")
        keys = ("version", "configuration", "readers", "selected_case_ids", "provenance")
        if any(previous.get(key) != manifest[key] for key in keys):
            raise ValueError("Run configuration or selected cases changed; use a new --out-dir")
        path.chmod(0o600)
        return previous
    if list(out.glob("results.*.jsonl")) or list(out.glob("attempts.*.jsonl")):
        raise ValueError(
            "Results or attempts without a manifest cannot be resumed; use a new --out-dir"
        )
    with private_file(path) as handle:
        json.dump(manifest, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    return manifest
