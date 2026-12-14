"""Ask Grok through the owner's Grok Build CLI, with no tools and an empty workspace.

The pinned agent binary runs directly, without the grok-build wrapper, which would install or
update the agent. Each call gets a new home folder holding only a link to the owner's keychain,
where the CLI keeps its login, and a copy of the CLI settings, so the owner's own skills and
plugins stay out. Cursor's built-in skills still reach the model, and so do the owner's Cursor user
rules unless he has emptied them; benchmark 3 empties them for every Grok call and b3_canary checks
that none is visible. Each call also gets a new empty workspace, a minimal
PATH, read-only ask mode (which refuses web search and fetch) and a pinned model. The reply counts
only if the CLI reports the pinned model and the stream holds no tool call.
"""

import json
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from evals.capability.invalid import InvalidRun
from evals.capability.isolation import OWNER
from evals.capability.tasks import ImagePrompt, Prompt

VERSION = "2026.12.10-878bda3"
GROK = OWNER / ".local/share/cursor-agent/versions" / VERSION / "cursor-agent"
MODEL = "grok-4.7-medium"
MODEL_LABEL = "Grok 4.7 256K Medium"
TIMEOUT = 600
LIMIT_WORDS = ("rate limit", "usage limit", "quota", "too many requests", "limit reached")
PREFIX = "Use no tools. Answer only from this message.\n"


def argv(workspace: Path) -> list[str]:
    return [
        str(GROK),
        "agent",
        "--print",
        "--output-format",
        "stream-json",
        "--mode",
        "ask",
        "--trust",
        "--workspace",
        str(workspace),
        "--model",
        MODEL,
    ]


def answer(raw: str, code: int, err: str) -> tuple[str, dict[str, int]]:
    """Return the final reply and its usage, or raise InvalidRun without quoting model text."""
    events = []
    for line in raw.splitlines():
        if line.strip().startswith("{"):
            try:
                events.append(json.loads(line))
            except ValueError:
                raise InvalidRun("no-tools", "grok stream was not JSON lines") from None
    results = [e for e in events if e.get("type") == "result"]
    if (
        code
        or not results
        or results[-1].get("is_error")
        or results[-1].get("subtype") != "success"
    ):
        lowered = err.lower()
        if any(word in lowered for word in LIMIT_WORDS):
            raise InvalidRun("vendor", "grok rate limit", cause="vendor")
        raise InvalidRun("no-tools", "grok invocation failed or returned no result")
    if any("tool" in str(e.get("type", "")) for e in events):
        raise InvalidRun("isolation", "grok made a tool call")
    models = {e.get("model") for e in events if e.get("type") == "system"}
    if models != {MODEL_LABEL}:
        raise InvalidRun("model", "grok model changed")
    text = results[-1].get("result")
    if not isinstance(text, str) or not text.strip():
        raise InvalidRun("no-tools", "grok returned no answer")
    usage = results[-1].get("usage") or {}
    return text, {key: int(usage.get(key) or 0) for key in ("inputTokens", "outputTokens")}


def ask(prompt: Prompt, runtime: Path) -> str:
    started = time.monotonic()
    disposition = "unverified"
    usage: dict[str, int] = {}
    try:
        with tempfile.TemporaryDirectory(prefix="grok-reader-") as tmp:
            root = Path(tmp).resolve()
            work, scratch, home = root / "work", root / "tmp", root / "home"
            for folder in (work, scratch, home / "Library", home / ".cursor"):
                folder.mkdir(parents=True)
            (home / "Library" / "Keychains").symlink_to(OWNER / "Library" / "Keychains")
            settings = OWNER / ".cursor" / "cli-config.json"
            if settings.exists():
                shutil.copyfile(settings, home / ".cursor" / "cli-config.json")
            env = {
                "HOME": str(home),
                "CURSOR_CLI_COMPAT": "1",
                "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
                "LANG": "en_US.UTF-8",
                "TERM": "dumb",
                "TMPDIR": str(scratch),
            }
            args = argv(work)
            if isinstance(prompt, ImagePrompt):
                # The pinned headless client takes an attachment via --image. Keep the
                # workspace empty and expose neither the capture path nor its OCR file.
                image = root / "page.png"
                image.write_bytes(prompt.png)
                args.extend(["--image", str(image)])
                prompt = prompt.text
            try:
                done = subprocess.run(  # noqa: S603 -- fixed binary, prompt on stdin
                    args,
                    input=(PREFIX + prompt).encode(),
                    capture_output=True,
                    cwd=work,
                    env=env,
                    timeout=TIMEOUT,
                    check=False,
                )
            except subprocess.TimeoutExpired:
                raise InvalidRun("no-tools", "grok timed out") from None
            if any(work.iterdir()):
                raise InvalidRun("isolation", "grok wrote into its workspace")
        text, usage = answer(
            done.stdout.decode(errors="replace"),
            done.returncode,
            done.stderr.decode(errors="replace"),
        )
        disposition = "accepted"
        return text
    finally:
        line = {
            "vendor": "grok",
            "client": VERSION,
            "disposition": disposition,
            "seconds": time.monotonic() - started,
            "total_tokens": sum(usage.values()) if usage else None,
            "cost_usd": None,
        }
        with (runtime / "no-tool-usage.jsonl").open("a", encoding="utf-8") as log:
            log.write(json.dumps(line) + "\n")
