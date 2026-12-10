"""Saved first-grader votes, so the two graders may vote on different days.

The protocol grades most answers with Claude and GPT. When one vendor's subscription refuses
runs, the other's votes are collected first and saved here; the later full grade reads them back
instead of asking again, so a preview and the final grade use the same vote.
"""

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from evals.capability.invalid import json_prompt
from evals.capability.tasks import Record, read_jsonl
from evals.capability.vendors import PAIR

GRADERS = PAIR


class VoteBook:
    """Append-only votes keyed by vendor, pinned runtime and the exact grading prompt."""

    def __init__(self, path: Path, pin: str) -> None:
        self._path = path
        self._pin = pin
        rows = read_jsonl(path) if path.exists() else []
        self._votes: dict[str, Record] = {row["key"]: row["vote"] for row in rows}

    def key(self, vendor: str, instruction: str, data: Record) -> str:
        prompt = json_prompt(instruction, data)
        return hashlib.sha256(json.dumps([vendor, self._pin, prompt]).encode()).hexdigest()

    def get(self, key: str) -> Record | None:
        return self._votes.get(key)

    def put(self, key: str, vendor: str, vote: Record) -> None:
        if key in self._votes:
            raise ValueError("a saved vote is never replaced")
        self._votes[key] = vote
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"key": key, "vendor": vendor, "vote": vote}) + "\n")


@dataclass(frozen=True)
class Panel:
    """Which graders vote now, and where their votes are saved for a later full grade."""

    vendors: tuple[str, ...] = GRADERS
    book: VoteBook | None = None

    @property
    def preview(self) -> bool:
        return self.vendors != GRADERS


FULL_PANEL = Panel()
