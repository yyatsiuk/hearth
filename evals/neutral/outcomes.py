"""The public result format contains only identifiers, verdicts and measurements."""

import csv
import io
from dataclasses import astuple, dataclass, fields
from pathlib import Path

VERDICTS = {"CORRECT", "INCORRECT", "NOT_ATTEMPTED"}


@dataclass(frozen=True)
class Outcome:
    id: str
    set: str
    arm: str
    verdict: str
    tool_calls: int | None
    input_tokens: int | None
    seconds: float | None

    @property
    def correct(self) -> bool:
        return self.verdict == "CORRECT"


COLUMNS = [f.name for f in fields(Outcome)]


def to_csv(rows: list[Outcome]) -> bytes:
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerow(COLUMNS)
    writer.writerows(astuple(r) for r in rows)
    return stream.getvalue().encode()


def read_csv(path: Path) -> list[Outcome]:
    with path.open(encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream)
        if reader.fieldnames != COLUMNS:
            raise ValueError(f"{path.name}: expected the seven outcome columns")
        rows = [
            Outcome(
                r["id"],
                r["set"],
                r["arm"],
                r["verdict"],
                int(r["tool_calls"]) if r["tool_calls"] else None,
                int(r["input_tokens"]) if r["input_tokens"] else None,
                float(r["seconds"]) if r["seconds"] else None,
            )
            for r in reader
        ]
    if len({(r.id, r.arm) for r in rows}) != len(rows):
        raise ValueError(f"{path.name}: duplicate question and arm")
    if any(r.verdict not in VERDICTS for r in rows):
        raise ValueError(f"{path.name}: unknown verdict")
    return rows
