"""Manual font/media A/B: real engine, isolated state, saved blocked/wall captures.

Run only when no other browser benchmark is active:
    uv run python -m tests.support.bulk_media_eval
No Firecrawl calls or baseline command; every live target comes from evals/cases.
"""

import asyncio
import json
import logging
import os
import shutil
import tempfile
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

from hearth.evalkit.cases import load_cases
from hearth.evalkit.report import Run, categories, metric_mean, report
from hearth.evalkit.runner import run_cases
from hearth.models import Document
from hearth.request_context import request_scope
from tests.support.bulk_media_filter import MediaFilterProbe

logger = logging.getLogger(__name__)


def isolated_run(home: Path) -> Path:
    home.mkdir()
    policy = home / "machine-policy.toml"
    policy.write_text("", encoding="utf-8")
    (home / "config.toml").write_text(
        "[policy_defaults]\ndefault_max_concurrency = 2\n", encoding="utf-8"
    )
    for key in tuple(os.environ):
        if key.startswith("HEARTH_"):
            del os.environ[key]
    os.environ.update(HEARTH_HOME=str(home), HEARTH_POLICY_FILE=str(policy))
    return home / "evals"


def seed_refusals(root: Path, source: Path) -> None:
    directory = root / "snapshots"
    directory.mkdir(parents=True)
    for case in load_cases():
        stored = source / "snapshots" / f"{case.id}.document.json"
        if not stored.exists():
            if case.expect == "login_wall":
                raise RuntimeError(f"Login-wall capture missing: {case.id}; refusing live request")
            continue
        doc = Document.model_validate_json(stored.read_text(encoding="utf-8"))
        valid = doc.url == case.url and doc.status in {"blocked", "login_wall", "consent_wall"}
        if case.expect == "login_wall" and not valid:
            raise RuntimeError(f"Login-wall capture invalid: {case.id}; refusing live request")
        if valid:
            shutil.copyfile(stored, directory / stored.name)


def regressions(before: Run, after: Run) -> tuple[str, ...]:
    failures = []
    original = categories(before)
    for category, rows in categories(after).items():
        for metric in ("recall", "spacing", "noise", "structure"):
            left, right = metric_mean(original[category], metric), metric_mean(rows, metric)
            if (
                left is not None
                and right is not None
                and (right > left if metric == "noise" else right < left)
            ):
                failures.append(f"{category}: {metric} {left:.6f} -> {right:.6f}")
        if sum(row.returned for row in rows) < sum(row.returned for row in original[category]):
            failures.append(f"{category}: fewer returned pages")
    return tuple(failures)


async def main() -> None:
    home = Path(tempfile.mkdtemp(prefix="ht-media-", dir="/tmp"))
    source = Path.home() / ".hearth/evals"
    logger.info("A/B artifacts: %s", home)
    runs = []
    for enabled in (False, True):
        label = "bulk-media-on" if enabled else "bulk-media-off"
        root = isolated_run(home / label)
        seed_refusals(root, source)
        logger.info("Starting %s; existing refusals reused, never retried", label)
        experiment = (
            patch("hearth.engine.browser.reader.BrowserFetch", MediaFilterProbe)
            if enabled
            else nullcontext()
        )
        with request_scope("batch"), experiment:
            run, directory = await run_cases(
                load_cases(), offline=False, label=label, root=root, reuse_blocked=True
            )
        runs.append(run)
        logger.info("%s\nRun: %s", report(run), directory)
    failures = regressions(*runs)
    result = {
        "enable_by_default": not failures,
        "category_regressions": failures,
        "real_firecrawl_credits": 0,
    }
    (home / "decision.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    logger.info("A/B decision: %s", json.dumps(result))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    asyncio.run(main())
