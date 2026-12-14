"""Frozen public task fields and the JSONL wire format used by the benchmark."""

import json
import os
import re
import tempfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Annotated, Any, Final, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

type Row = Literal[
    "A1",
    "A2",
    "B1",
    "B2",
    "B3",
    "B4",
    "B5",
    "B6",
    "B7",
    "C1",
    "C2",
    "R1",
    "R2",
    "R3",
    "R4",
    "R5",
    "R6",
    "R7",
    "R8",
    "T1",
    "W1",
    "W2",
    "W3",
]
# Benchmark 2 draws each hard row twice: hard tasks carry no tier, very hard tasks this one.
type Tier = Literal["very hard"]
VERY_HARD: Final = "very hard"
# Benchmark 3's R rows are those very hard strata under a new name. Grading and
# authoring follow the benchmark 2 row; the public id keeps the R name.
DIAL_ROW: Final[dict[str, str]] = {
    "R1": "B1",
    "R2": "B2",
    "R4": "B3",
    "R5": "B4",
    "R6": "B5",
    "R7": "B6",
    "R8": "B7",
}
TASK_ID: Final = r"(?:[ABC][1-7]|R[1-8]|T1|W[1-3])-\d+"


def behaves_as(row: str) -> str:
    """The benchmark 1 or 2 row whose rules this row uses."""
    return DIAL_ROW.get(row, row)


def graded_as(row: str, source_row: str | None = None) -> str:
    """T1 is graded by the row its document was drawn from. Other rows use behaves_as."""
    if row == "T1" and source_row in set(DIAL_ROW.values()):
        return source_row
    return behaves_as(row)


@dataclass(frozen=True, repr=False)
class ImagePrompt:
    """Private input to a no-tool role. The PNG is an attachment, never prompt text."""

    text: str
    png: bytes


type Outcome = Literal["CORRECT", "WRONG", "NO ANSWER"]
type Prompt = str | ImagePrompt
type Invoke = Callable[[str, Prompt, Path], str]
type Record = dict[str, Any]
type ShortText = Annotated[str, Field(min_length=1, max_length=500)]
type Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class FreshAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    gold: ShortText


class Task(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(pattern=r"^(?:A[12]|B[1-7]|C[12]|R[1-8]|T1|W[1-3])-\d{2,}$")
    row: Row
    url: str = Field(pattern=r"^https?://[^\s]+$")
    question: str = Field(min_length=1, max_length=2000)
    gold: ShortText
    accepted: tuple[ShortText, ...] = ()
    locator: ShortText
    valid_as_of: date
    adapter: bool = False
    walled: bool = False
    lenient_hashes: tuple[Digest, ...] = ()
    position: int | None = Field(default=None, ge=0)
    page: int | None = Field(default=None, ge=1)
    start_second: float | None = Field(default=None, ge=0)
    title: str | None = None
    heading: str | None = None
    cause: str | None = None
    restored_answers: tuple[ShortText, ...] = ()
    page_types: tuple[str, ...] = ()
    manual_gold: bool = False
    tier: Tier | None = None
    price_question: str | None = Field(default=None, max_length=500)
    price_gold: ShortText | None = None
    catalog_host: bool = False
    price_unavailable: bool = False
    source_row: str | None = None

    @model_validator(mode="after")
    def consistent(self) -> Self:
        if self.row != self.id.split("-")[0]:
            raise ValueError("row and task id disagree")
        if behaves_as(self.row) == "B5" and (
            not self.lenient_hashes
            or any(
                re.fullmatch("[a-f0-9]{64}", value) is None for value in (self.gold, *self.accepted)
            )
        ):
            raise ValueError("code-block gold requires strict and lenient SHA-256 hashes")
        return self

    @property
    def unreadable(self) -> bool:
        return self.walled or self.row in {"C2", "W3"}

    @property
    def forms(self) -> tuple[str, ...]:
        return (self.gold, *self.accepted)


def read_jsonl(path: Path) -> list[Record]:
    with path.open(encoding="utf-8") as source:
        rows = [json.loads(line) for line in source if line.strip()]
    if any(not isinstance(row, dict) for row in rows):
        raise ValueError(f"expected JSON objects in {path.name}")
    return rows


def write_jsonl(path: Path, rows: Iterable[Record]) -> None:
    """A failed grade or interrupted replacement never leaves a partial JSONL file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=path.parent, mode="w", encoding="utf-8", delete=False
    ) as out:
        scratch = Path(out.name)
        try:
            for row in rows:
                out.write(json.dumps(row, ensure_ascii=False) + "\n")
            out.flush()
            os.fsync(out.fileno())
            scratch.replace(path)
        finally:
            scratch.unlink(missing_ok=True)


def read_tasks(path: Path) -> dict[str, Task]:
    tasks: dict[str, Task] = {}
    for record in read_jsonl(path):
        task = Task.model_validate(record)
        if task.id in tasks:
            raise ValueError(f"duplicate task {task.id}")
        tasks[task.id] = task
    return tasks
