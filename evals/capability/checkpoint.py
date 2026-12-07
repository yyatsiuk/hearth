"""Commit a measured attempt or restore the stopped Hearth home to its pre-attempt state."""

import json
import shutil
from collections.abc import Callable
from pathlib import Path
from uuid import uuid4

from evals.capability import invalid
from evals.capability.commands import ARMS
from evals.capability.tasks import Record, read_jsonl, write_jsonl


def begin(batch: Path, task: str, arm: str, *, attempt: int = 1, number: int = 1) -> Record:
    item: Record = {
        "id": task,
        "arm": arm,
        "attempt_id": uuid4().hex,
        "attempt": attempt,
        "pass": number,
    }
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
    if arm not in {*ARMS, "cx_cached"} or not item.get("attempt_id"):
        raise ValueError("unrecognized in-flight checkpoint")
    committed = next((r for r in records if (r["id"], r["arm"]) == (task, arm)), None)
    rollback = committed is None or committed.get("failure_cause") == "invalid_exhausted"
    journal = batch / "invalid-runs.jsonl"
    if committed is None and not any(
        r.get("attempt_id") == item["attempt_id"] for r in read_jsonl(journal)
    ):
        invalid.record(
            batch,
            task,
            arm,
            "interrupted",
            "interrupted before result commit",
            attempt_id=item["attempt_id"],
            origin="runner",
            cause="harness",
            **{k: item[k] for k in ("attempt", "pass") if k in item},
        )
    if arm in {"cc_hearth", "cx_hearth"}:
        backup, home = batch / ".before-attempt", batch / arm
        if home.exists():
            try:
                stop(home)
            except Exception as exc:
                # A stop error leaves the marker and snapshot available to the next operator.
                write_jsonl(
                    batch / "operator-attention.json",
                    [
                        {**item, "step": "daemon stop", "error": type(exc).__name__},
                    ],
                )
                return False
        if rollback:
            if not backup.is_dir():
                raise ValueError("missing pre-attempt Hearth snapshot")
            if home.exists():
                shutil.rmtree(home)
            shutil.copytree(backup, home, symlinks=True)
    (batch / "operator-attention.json").unlink(missing_ok=True)
    clear(batch)
    return rollback
