"""Commit a measured attempt or restore the stopped Hearth home to its pre-attempt state."""

import json
import shutil
from collections.abc import Callable
from pathlib import Path
from uuid import uuid4

from evals.capability import invalid
from evals.capability.commands import ARMS
from evals.capability.tasks import Record, read_jsonl, write_jsonl


def begin(batch: Path, task: str, arm: str) -> Record:
    item: Record = {"id": task, "arm": arm, "attempt_id": uuid4().hex}
    if arm in {"cc_hearth", "cx_hearth"}:
        snapshot = batch / ".before-attempt"
        # A crash while copying precedes the marker and any agent invocation.
        if snapshot.exists():
            shutil.rmtree(snapshot)
        shutil.copytree(batch / arm, snapshot, symlinks=True)
    write_jsonl(batch / "in-flight.json", [item])
    return item


def clear(batch: Path) -> None:
    (batch / "in-flight.json").unlink(missing_ok=True)
    backup = batch / ".before-attempt"
    if backup.exists():
        shutil.rmtree(backup)


def recover(batch: Path, records: list[Record], stop: Callable[[Path], None]) -> bool:
    marker = batch / "in-flight.json"
    if not marker.exists():
        return False
    item = json.loads(marker.read_bytes())
    task, arm = item["id"], item["arm"]
    if any(r["id"] == task and r["arm"] == arm for r in records):
        clear(batch)
        return False
    if arm not in {*ARMS, "cx_cached"} or not item.get("attempt_id"):
        raise ValueError("unrecognized in-flight checkpoint")
    journal = batch / "invalid-runs.jsonl"
    if not any(r.get("attempt_id") == item["attempt_id"] for r in read_jsonl(journal)):
        invalid.record(
            batch,
            task,
            arm,
            "interrupted",
            "interrupted before result commit",
            attempt_id=item["attempt_id"],
        )
    if arm in {"cc_hearth", "cx_hearth"}:
        backup, home = batch / ".before-attempt", batch / arm
        if not backup.is_dir():
            raise ValueError("missing pre-attempt Hearth snapshot")
        if home.exists():
            stop(home)
            shutil.rmtree(home)
        # Keep the backup until the marker is cleared, even across a second interruption.
        shutil.copytree(backup, home, symlinks=True)
    clear(batch)
    return True
