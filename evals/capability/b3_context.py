"""How many tokens the main model held when it answered, read from a run's transcript.

Only the usage fields of `assistant` events are read; no message text is kept.
"""

import json
from pathlib import Path
from typing import Any

# The three input classes of one request: together, the context the model was given.
INPUT_FIELDS = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")


def transcript_path(root: Path, record: dict[str, Any], batch: str = "batch") -> Path:
    """Where the runner wrote this run's transcript (b3_runner: `<id>-<arm>[-passN].jsonl`)."""
    run_pass = int(record["pass"])
    suffix = "" if run_pass == 1 else f"-pass{run_pass}"
    name = f"{record['id']}-{record['arm']}{suffix}.jsonl"
    return root / "lanes" / f"{batch}-{record['row']}" / "transcripts" / name


def _usage(line: str) -> tuple[str, dict[str, Any]] | None:
    """(message id, usage) of a main-model assistant event; None for anything else."""
    try:
        event = json.loads(line)
    except json.JSONDecodeError:
        return None
    if not isinstance(event, dict) or event.get("type") != "assistant":
        return None
    message = event.get("message")
    if not isinstance(message, dict) or "haiku" in str(message.get("model", "")):
        return None  # WebFetch's page digests run on a smaller model, not the answering one
    usage = message.get("usage")
    return (str(message.get("id", "")), usage) if isinstance(usage, dict) else None


def context_tokens(path: Path) -> float | None:
    """Input tokens of the last main-model request: the context it held when it answered."""
    if not path.exists():
        return None
    last: dict[str, Any] | None = None
    seen: set[str] = set()
    with path.open(encoding="utf-8") as lines:
        for line in lines:
            found = _usage(line)
            if found is None:
                continue
            message_id, usage = found
            # One message can arrive as several events; its first carries the request's input.
            if message_id and message_id in seen:
                continue
            seen.add(message_id)
            last = usage
    if last is None:
        return None
    values = [last.get(field) for field in INPUT_FIELDS]
    numbers = [v for v in values if isinstance(v, int | float) and not isinstance(v, bool)]
    return float(sum(numbers)) if numbers else None
