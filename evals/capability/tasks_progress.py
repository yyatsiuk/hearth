"""Resume completed benchmark observations after a model error or a manual capture pause."""

import fcntl
import hashlib
import json
from collections.abc import Callable, Iterable
from pathlib import Path

from evals.capability.tasks import Record, read_jsonl, write_jsonl
from evals.neutral.sample import external


def completed(
    private: Path,
    output: Path,
    identity: Record,
    inputs: Iterable[Record],
    measure: Callable[[Record], Record],
) -> list[Record]:
    # Output names identify one measurement; a later refresh uses a new output name.
    name = hashlib.sha256(str(output.resolve()).encode()).hexdigest()
    folder = external(private / "progress" / name)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (folder / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        manifest = folder / "inputs.jsonl"
        identity = json.loads(json.dumps(identity, sort_keys=True))
        if manifest.exists() and read_jsonl(manifest) != [identity]:
            raise ValueError("inputs for a resumed measurement changed; use a new output path")
        write_jsonl(manifest, [identity])
        rows = []
        for index, item in enumerate(inputs):
            path = folder / f"{index}.jsonl"
            if path.exists():
                (saved,) = read_jsonl(path)
            else:
                saved = measure(item)
                write_jsonl(path, [saved])
            rows.append(saved)
        return rows


def file_digest(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()
