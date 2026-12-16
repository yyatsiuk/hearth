"""The frozen sample and its private on-disk representation."""

import csv
import hashlib
import json
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import NotRequired, TypedDict

KIT = Path(__file__).resolve().parent
SAMPLE = KIT / "sample.csv"
SETS = ("simpleqa", "sealqa", "frames")
FROZEN_SHA256 = "ef66a488908e28b08b3bb2e98af0939fa14e1293b0dc5309aca3822271db0d01"


class Source(TypedDict):
    question: str
    gold: str
    freshness: NotRequired[str]
    effective_year: NotRequired[str]


class Question(Source):
    set: str
    id: str
    core: bool


@dataclass(frozen=True)
class Sample:
    id: str
    core: bool

    @property
    def dataset(self) -> str:
        return self.id.split("-", 1)[0]


def question_id(dataset: str, question: str) -> str:
    return f"{dataset}-{hashlib.sha256(question.encode('utf-8')).hexdigest()[:10]}"


def load_sample(path: Path = SAMPLE) -> list[Sample]:
    with path.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    if not rows or any(
        not re.fullmatch(r"(simpleqa|frames|sealqa)-[0-9a-f]{10}", row["id"])
        or row["core"] not in {"0", "1"}
        for row in rows
    ):
        raise ValueError("invalid sample manifest")
    if len({row["id"] for row in rows}) != len(rows):
        raise ValueError("duplicate id in sample manifest")
    return [Sample(row["id"], row["core"] == "1") for row in rows]


def default_directory() -> Path | None:
    root = os.environ.get("HEARTH_EVALS_DIR")
    return Path(root).expanduser() / "neutral" if root else None


def external(path: Path) -> Path:
    resolved = path.expanduser().resolve()
    if resolved.is_relative_to(KIT.parents[1]):
        raise ValueError("choose a private output location outside the repository")
    return resolved


def write_private(path: Path, data: bytes) -> None:
    """Replace on the same filesystem, only after a complete, owner-only write."""
    path = external(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)  # noqa: SIM115
    name = Path(tmp.name)
    try:
        with tmp:
            tmp.write(data)
        # Windows cannot rename a file that is still open, so the write is closed first.
        name.replace(path)
    finally:
        name.unlink(missing_ok=True)


def load_questions(path: Path) -> list[Question]:
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != FROZEN_SHA256:
        raise ValueError("questions.jsonl differs from the frozen sample; run fetch_questions.py")
    return [json.loads(line) for line in raw.splitlines()]
