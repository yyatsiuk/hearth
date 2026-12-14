"""Count the Cursor user rules Grok can see, before and after each pass with Grok arms.

The owner empties his Cursor user rules for the Grok passes (PROTOCOL-3, gk_rules_canary). Grok's
own blocks (agent skills, tool lists, a rules block, system reminders) mention the web, so a canary
that flagged any rule mentioning the web would always fire. This one counts user rules instead.
The pilot's check on 2026-12-10 found five, four of them stored with the account rather than in
the local settings. A record keeps counts and hashes, never rule text.
"""

import hashlib
import json
import os
import re
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path

from evals.capability import grok
from evals.capability.b3_plan import BenchTask, arms_for
from evals.capability.invalid import Cause, InvalidRun

# The pilot's wording, so its baseline hash stays comparable.
PROMPT = (
    "Your context may include user rules from the user's Cursor settings (not built-in skills, "
    'not this message). Reply with JSON only: {"has_user_rules": true or false, '
    '"rules": [each user rule, verbatim]}.'
)
# The model sometimes answers a listing prompt with nothing; one reply is not enough to call a
# pass clean (pilot, 2026-12-10).
TRIES = 3
# A private file of accepted rule-set hashes, one per line (never the rule text).
ACCEPTED_ENV = "CAPBENCH_GROK_ACCEPTED_RULES_FILE"
LOG = "grok-canary.jsonl"

type Ask = Callable[[str, Path], str]


class CanaryFailure(SystemExit):
    def __init__(self, message: str, *, vendor_only: bool) -> None:
        super().__init__(message)
        self.vendor_only = vendor_only


def rules(reply: str) -> list[str] | None:
    """The user rules a reply lists, or None when it is not the asked JSON or contradicts itself."""
    found = re.search(r"\{.*\}", reply, re.S)
    if not found:
        return None
    try:
        data = json.loads(found.group(0))
    except ValueError:
        return None
    listed = data.get("rules") if isinstance(data, dict) else None
    flag = data.get("has_user_rules") if isinstance(data, dict) else None
    if not isinstance(listed, list) or not isinstance(flag, bool):
        return None
    items = [str(rule) for rule in listed if str(rule).strip()]
    return items if flag == bool(items) else None


def check(folder: Path, ask: Ask = grok.ask, tries: int = TRIES) -> dict[str, object]:
    """Ask several times. Clean only when every reply is readable and lists no rule."""
    folder.mkdir(parents=True, exist_ok=True)
    counts: list[int | None] = []
    hashes: set[str] = set()
    failures: list[str] = []
    causes: list[Cause] = []
    for _ in range(tries):
        try:
            listed = rules(ask(PROMPT, folder))
        except InvalidRun as failure:
            failures.append(failure.reason)
            causes.append(failure.cause)
            listed = None
        except (OSError, ValueError) as error:
            failures.append(f"Grok check failed ({type(error).__name__})")
            causes.append("harness")
            listed = None
        counts.append(None if listed is None else len(listed))
        if listed:
            hashes.add(hashlib.sha256("\n".join(listed).encode()).hexdigest()[:16])
    return {
        "counts": counts,
        "hashes": sorted(hashes),
        "failures": failures,
        "failure_causes": causes,
        "clean": all(count == 0 for count in counts),
    }


def guard(
    batch: Path,
    tasks: Sequence[BenchTask],
    number: int,
    stage: str,
    ask: Ask = grok.ask,
) -> dict[str, object] | None:
    """Run the canary for a pass that includes a Grok arm. A failed check before the pass stops
    it, so no Grok run is spent on a result the report would exclude; after the pass it labels
    the pass instead."""
    if not any(arm.startswith("gk_") for task in tasks for arm in arms_for(task, number)):
        return None
    # Its own folder, so the canary's calls stay out of the grader's usage log.
    record = {"stage": stage, "pass": number, "at": datetime.now(UTC).isoformat()}
    record |= check(batch / "canary", ask)
    if not record["clean"] and _accepted(record):
        # The owner's account carries a fixed rule set he chose to keep. The pass runs and is
        # labelled with it instead of being stopped.
        record["accepted"] = "account rules"
    with (batch / LOG).open("a", encoding="utf-8") as log:
        log.write(json.dumps(record) + "\n")
    counts = [count for count in record["counts"] if isinstance(count, int)]  # type: ignore[attr-defined]
    if stage == "before" and not record["clean"] and not record.get("accepted"):
        failed = TRIES - len(counts)
        # A visible rule or an unreadable reply without a vendor error needs review.
        vendor_only = (
            not any(counts) and failed > 0 and record.get("failure_causes") == ["vendor"] * failed
        )
        raise CanaryFailure(
            f"Grok canary: {max(counts, default=0)} Cursor user rules visible. "
            f"{failed} of {TRIES} replies failed or were unreadable."
            + (" Empty the rules in Cursor and run again." if any(counts) else ""),
            vendor_only=vendor_only,
        )
    return record


def _accepted(record: dict[str, object]) -> bool:
    """Every reply listed a rule set whose hash the owner's private file accepts."""
    path = os.environ.get(ACCEPTED_ENV, "")
    hashes, counts = record.get("hashes"), record.get("counts")
    if not path or not isinstance(hashes, list) or not hashes or not isinstance(counts, list):
        return False
    if len(counts) != TRIES or not all(isinstance(count, int) and count > 0 for count in counts):
        return False  # Every reply must be readable and list the same accepted rules.
    accepted = {line.strip() for line in Path(path).read_text().splitlines() if line.strip()}
    return set(hashes) <= accepted


def contaminated(batch: Path) -> bool:
    """True when any canary record for this batch was not clean."""
    path = batch / LOG
    if not path.is_file():
        return False
    return any(
        not (row := json.loads(line)).get("clean") and not row.get("accepted")
        for line in path.read_text().splitlines()
        if line.strip()
    )
