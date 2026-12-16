"""Explicitly invoked paid baseline capture. Never called by tests or normal evals."""

import json
import shutil
import subprocess
import time
from pathlib import Path

from hearth.evalkit.cases import Case


def firecrawl(cases: tuple[Case, ...], directory: Path, max_credits: int) -> None:
    if max_credits < len(cases):
        raise ValueError(f"Refusing {len(cases)} scrape calls with a budget of {max_credits}")
    executable = shutil.which("firecrawl")
    if not executable:
        raise ValueError("The firecrawl CLI is not installed")
    directory.mkdir(parents=True, exist_ok=True)
    for case in cases:
        start = time.monotonic()
        # A single basic scrape per case, with no premium formats or fallback retries.
        proc = subprocess.run(  # noqa: S603 - validated executable and argv, never a shell
            [
                executable,
                "scrape",
                case.url,
                "--only-main-content",
                "--format",
                "markdown",
                "--json",
            ],
            capture_output=True,
            text=True,
            timeout=120,
            encoding="utf-8",
            check=False,
        )
        status = "error"
        markdown = ""
        if proc.returncode == 0:
            payload = json.loads(proc.stdout)
            data = payload.get("data", payload)
            markdown = data.get("markdown", "")
            status = "ok" if markdown else "error"
        (directory / f"{case.id}.md").write_text(markdown, encoding="utf-8", newline="\n")
        (directory / f"{case.id}.json").write_text(
            json.dumps(
                {
                    "status": status,
                    "ms": int((time.monotonic() - start) * 1000),
                    "error": None
                    if status == "ok"
                    else f"Firecrawl failed (exit {proc.returncode})",
                }
            ),
            encoding="utf-8",
            newline="\n",
        )
