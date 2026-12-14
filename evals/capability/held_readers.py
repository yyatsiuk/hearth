"""Gold rechecks whose second reader is held by its vendor's limit.

The after check must capture each page within 24 hours of the scored run, but the GPT reader runs
through the Codex subscription, which can refuse runs for days. A held reader raises HeldReader;
the check then records the capture as pending, and `refresh finish` reads it once the limit
resets. Replies are saved by vendor, pinned runtime and exact prompt, so the reader that answered
first is never asked again and the finished check uses its original answer.
"""

import hashlib
import json
from pathlib import Path

from evals.capability.tasks import ImagePrompt, Invoke, Prompt, read_jsonl


class HeldReader(Exception):
    """A reader whose vendor limit is held; the capture waits for it."""

    def __init__(self, vendor: str) -> None:
        super().__init__(f"the {vendor} reader is held until its vendor limit resets")
        self.vendor = vendor


class ReplyBook:
    """Append-only raw replies that parsed as a JSON object."""

    def __init__(self, path: Path, pin: str) -> None:
        self._path = path
        self._pin = pin
        rows = read_jsonl(path) if path.exists() else []
        self._replies: dict[str, str] = {row["key"]: row["reply"] for row in rows}

    def _key(self, vendor: str, prompt: Prompt) -> str:
        # The same frozen question can have different pixels before and after the run.
        content = (
            [prompt.text, hashlib.sha256(prompt.png).hexdigest()]
            if isinstance(prompt, ImagePrompt)
            else prompt
        )
        return hashlib.sha256(json.dumps([vendor, self._pin, content]).encode()).hexdigest()

    def get(self, vendor: str, prompt: Prompt) -> str | None:
        return self._replies.get(self._key(vendor, prompt))

    def put(self, vendor: str, prompt: Prompt, reply: str) -> None:
        key = self._key(vendor, prompt)
        if key in self._replies:
            raise ValueError("a saved reply is never replaced")
        self._replies[key] = reply
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"key": key, "vendor": vendor, "reply": reply}) + "\n")


def _object(reply: str) -> bool:
    raw = reply.strip()
    if raw.startswith("```json\n") and raw.endswith("\n```"):
        raw = raw[8:-4]
    try:
        return isinstance(json.loads(raw), dict)
    except ValueError:
        return False


def reading(invoke: Invoke, book: ReplyBook, held: frozenset[str] = frozenset()) -> Invoke:
    """Answer from saved replies first; a held vendor raises HeldReader instead of running."""

    def ask(vendor: str, prompt: Prompt, runtime: Path) -> str:
        saved = book.get(vendor, prompt)
        if saved is not None:
            return saved
        if vendor in held:
            raise HeldReader(vendor)
        reply = invoke(vendor, prompt, runtime)
        if _object(reply):
            book.put(vendor, prompt, reply)
        return reply

    return ask
