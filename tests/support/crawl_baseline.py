"""Exact original-source benchmark: uv run python -m tests.support.crawl_baseline --revision <rev>.

Archives the given revision under a fresh HEARTH_HOME; a subprocess imports that archived src
before the installed checkout. Uses the current venv's dependencies and identical
authored site, output checks, traffic observations and Chrome RSS sampler.
"""

import argparse
import asyncio
import inspect
import io
import json
import logging
import os
import subprocess
import sys
import tarfile
import tempfile
import time
from dataclasses import asdict
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from hearth.cache.store import SQLiteCache
from hearth.config import BrowserSettings, PolicySettings, Settings
from hearth.crawl.run import CrawlContext, SiteReader, crawl_site
from hearth.engine import Engine
from hearth.models import CrawlOptions, CrawlResult
from hearth.policy.gate import PolicyGate
from tests.support.crawl_bench_site import (
    MemorySample,
    RequestLog,
    RequestSample,
    benchmark_site,
    check_documents,
    memory_metrics,
    request_metrics,
    sample_memory,
)

logger = logging.getLogger(__name__)


class Arguments(BaseModel):
    model_config = ConfigDict(frozen=True)
    pages: int = Field(default=200, ge=2, le=500)
    revision: str = Field(pattern=r"^[0-9a-f]{7,40}$")
    child_home: Path | None = None


def launch_original(arguments: Arguments) -> int:
    home = Path(tempfile.mkdtemp(prefix="hearth-crawl-baseline-"))
    policy = home / "policy.toml"
    policy.write_text("", encoding="utf-8")
    repository = Path(__file__).resolve().parents[2]
    revision = subprocess.check_output(
        ["git", "rev-parse", arguments.revision], cwd=repository, text=True, encoding="utf-8"
    ).strip()
    archive = subprocess.check_output(
        ["git", "archive", "--format=tar", revision, "src/hearth"], cwd=repository
    )
    source = home / "original"
    with tarfile.open(mode="r:", fileobj=io.BytesIO(archive)) as snapshot:
        snapshot.extractall(source, filter="data")
    # Child configuration is explicit; do not inspect or inherit credential environment variables.
    environment = {
        key: os.environ[key]
        for key in ("PATH", "HOME", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE")
        if key in os.environ
    }
    environment.update(
        HEARTH_HOME=str(home),
        HEARTH_POLICY_FILE=str(policy),
        PYTHONPATH=os.pathsep.join((str(source / "src"), str(repository))),
    )
    logger.info("Exact baseline revision=%s HEARTH_HOME=%s", revision, home)
    child = subprocess.run(
        [
            sys.executable,
            "-m",
            "tests.support.crawl_baseline",
            "--child-home",
            str(home),
            "--pages",
            str(arguments.pages),
            "--revision",
            revision,
        ],
        cwd=repository,
        env=environment,
        check=False,
    )
    return child.returncode


def imported_sources(home: Path) -> dict[str, str]:
    sources = {}
    for target in (Engine, PolicyGate, SQLiteCache, crawl_site):
        filename = inspect.getsourcefile(target)
        assert filename is not None
        path = Path(filename).resolve()
        assert path.is_relative_to((home / "original" / "src").resolve()), path
        sources[target.__name__] = str(path)
    return sources


async def original_run(home: Path, arguments: Arguments) -> dict[str, object]:
    sources = imported_sources(home)
    settings = Settings(
        browser=BrowserSettings(max_tabs=4),
        policy_defaults=PolicySettings(allow_private_hosts=True),
    )
    gate = PolicyGate(settings)
    cache = SQLiteCache(home / "cache.db", settings.cache)
    reader = SiteReader(gate=gate)
    stopped = asyncio.Event()
    samples: tuple[MemorySample, ...] = ()
    requests: RequestLog | None = None
    observations: tuple[RequestSample, ...] = ()

    def progress(result: CrawlResult) -> None:
        if len(result.pages) and len(result.pages) % 25 == 0:
            logger.info("Original revision: %s pages completed", len(result.pages))

    try:
        with benchmark_site(arguments.pages) as (base, requests):
            async with Engine(settings, cache=cache, gate=gate) as engine:
                async with engine.browser.page():
                    pass
                sampler = asyncio.create_task(sample_memory(engine.browser, stopped))
                started = time.monotonic()
                try:
                    async with asyncio.timeout(max(90, arguments.pages * 5)):
                        result = await crawl_site(
                            engine,
                            base + "/page/000",
                            home / "pages",
                            CrawlOptions(limit=arguments.pages, max_depth=1, include=("/page/*",)),
                            context=CrawlContext(
                                reader=reader, roots=(home,), job_id="original", progress=progress
                            ),
                        )
                    elapsed = time.monotonic() - started
                finally:
                    stopped.set()
                    samples = await sampler
    finally:
        await reader.close()
        if requests is not None:
            observations = requests.snapshot()
            (home / "requests.json").write_text(
                json.dumps([asdict(sample) for sample in observations], indent=2) + "\n",
                encoding="utf-8",
            )
        (home / "memory.json").write_text(
            json.dumps([asdict(sample) for sample in samples], indent=2) + "\n", encoding="utf-8"
        )
    traffic = request_metrics(observations, interval_floor_s=1, concurrency_cap=2)
    traffic.pop("requests")
    expected = {"/robots.txt", *(f"/page/{index:03d}" for index in range(arguments.pages))}
    exact_requests = (
        len(observations) == arguments.pages + 1
        and {sample.path for sample in observations} == expected
    )
    documents = check_documents(result, arguments.pages)
    successful = sum(page.status == "ok" and page.file is not None for page in result.pages)
    return {
        "revision": arguments.revision,
        "source_files": sources,
        "methodology": (
            "Exact git-archived original Engine, PolicyGate, SQLiteCache and serial crawl; "
            "same current venv dependencies, generated site and checks. Includes robots, "
            "crawl/extraction/file writes; excludes about:blank Chrome warmup and shutdown."
        ),
        "elapsed_s": elapsed,
        "pages_per_minute": successful / elapsed * 60,
        "documents": documents,
        "traffic": {**traffic, "exact_expected_requests": exact_requests},
        "memory": memory_metrics(samples),
        "cache": await cache.stats(),
        "artifacts": str(home),
        "passed": documents["documents_passed"] and traffic["caps_passed"] and exact_requests,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pages", type=int, default=200)
    parser.add_argument(
        "--revision",
        required=True,
        help="Hex revision in this checkout to archive and benchmark",
    )
    parser.add_argument("--child-home", type=Path, help=argparse.SUPPRESS)
    arguments = Arguments(**vars(parser.parse_args()))
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    if arguments.child_home is None:
        raise SystemExit(launch_original(arguments))
    report = asyncio.run(original_run(arguments.child_home, arguments))
    (arguments.child_home / "result.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )
    sys.stdout.write(json.dumps(report, indent=2) + "\n")
    if not report["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
