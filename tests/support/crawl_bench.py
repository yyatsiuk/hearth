"""Manual real-browser benchmark: uv run python -m tests.support.crawl_bench.

Use --pages 12 for a smoke run. The default runs 200 pages in each of three modes:
legacy pacing with one worker, then adaptive pacing with eight workers and 4/8 tabs.
Chrome is warmed with about:blank before timing; each mode has its own empty SQLite
cache and owned browser. Runtime artifacts remain in the printed temporary HEARTH_HOME.
No credentials, user's browser, remote pages, or shared services are used.
Use --modes parallel_tabs4 parallel_tabs8 to keep an earlier baseline; --memory-only
measures four/eight loaded contexts without HTTP. The full run includes those probes.
"""

import argparse
import asyncio
import json
import logging
import os
import sys
import tempfile
import time
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from hearth.cache.store import SQLiteCache
from hearth.config import BrowserSettings, PolicySettings, Settings
from hearth.crawl.run import CrawlContext, SiteReader, crawl_site
from hearth.engine import Engine
from hearth.engine.browser.driver import ChromeManager
from hearth.models import CrawlOptions, CrawlResult
from hearth.policy.gate import PolicyGate
from hearth.ports import Admission
from hearth.request_context import request_scope
from tests.support.crawl_bench_site import (
    MemorySample,
    RequestLog,
    RequestSample,
    benchmark_site,
    check_documents,
    memory_metrics,
    page_html,
    request_metrics,
    request_trace,
    sample_memory,
)

logger = logging.getLogger(__name__)
type ModeName = Literal["sequential_legacy", "parallel_tabs4", "parallel_tabs8"]


class Arguments(BaseModel):
    model_config = ConfigDict(frozen=True)
    pages: int = Field(default=200, ge=2, le=500)
    memory_only: bool = False
    trace: bool = False
    modes: tuple[ModeName, ...] = ("sequential_legacy", "parallel_tabs4", "parallel_tabs8")


@dataclass(frozen=True)
class Mode:
    name: str
    workers: int
    max_tabs: int
    legacy: bool = False


class LegacyGate(PolicyGate):
    """Use the unchanged single-scrape pacing branch within the new crawler."""

    @asynccontextmanager
    async def slot(self, url: str) -> AsyncIterator[Admission]:
        with request_scope("scrape"):
            async with super().slot(url) as admission:
                yield admission


@contextmanager
def isolated_home() -> Iterator[Path]:
    home = Path(tempfile.mkdtemp(prefix="hearth-crawl-bench-"))
    policy = home / "policy.toml"
    policy.write_text("", encoding="utf-8")
    previous = {key: value for key, value in os.environ.items() if key.startswith("HEARTH_")}
    for key in previous:
        del os.environ[key]
    os.environ.update(HEARTH_HOME=str(home), HEARTH_POLICY_FILE=str(policy))
    try:
        yield home
    finally:
        for key in tuple(os.environ):
            if key.startswith("HEARTH_"):
                del os.environ[key]
        os.environ.update(previous)


def progress_logger(name: str) -> Callable[[CrawlResult], None]:
    reported = 0

    def progress(result: CrawlResult) -> None:
        nonlocal reported
        count = len(result.pages)
        if count >= reported + 25:
            logger.info("%s: %s pages completed", name, count)
            reported = count

    return progress


async def run_mode(home: Path, mode: Mode, pages: int) -> dict[str, object]:
    run_home = home / mode.name
    run_home.mkdir()
    settings = Settings(
        browser=BrowserSettings(max_tabs=mode.max_tabs),
        policy_defaults=PolicySettings(allow_private_hosts=True),
    )
    gate = LegacyGate(settings) if mode.legacy else PolicyGate(settings)
    cache = SQLiteCache(run_home / "cache.db", settings.cache)
    reader = SiteReader(gate=gate)
    stopped = asyncio.Event()
    samples: tuple[MemorySample, ...] = ()
    observations: tuple[RequestSample, ...] = ()
    requests: RequestLog | None = None
    logger.info(
        "Starting %s: pages=%s workers=%s tabs=%s", mode.name, pages, mode.workers, mode.max_tabs
    )
    try:
        with benchmark_site(pages) as (base, requests):
            async with Engine(settings, cache=cache, gate=gate) as engine:
                async with engine.browser.page():
                    pass  # Warm only the browser, not the site, scheduler or content cache.
                sampler = asyncio.create_task(sample_memory(engine.browser, stopped))
                started = time.monotonic()
                try:
                    async with asyncio.timeout(max(90, pages * 5)):
                        result = await crawl_site(
                            engine,
                            base + "/page/000",
                            run_home / "pages",
                            CrawlOptions(limit=pages, max_depth=1, include=("/page/*",)),
                            context=CrawlContext(
                                workers=mode.workers,
                                reader=reader,
                                roots=(home,),
                                job_id=mode.name,
                                progress=progress_logger(mode.name),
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
            (run_home / "requests.json").write_text(
                json.dumps([asdict(sample) for sample in observations], indent=2) + "\n",
                encoding="utf-8",
            )
        (run_home / "memory.json").write_text(
            json.dumps([asdict(sample) for sample in samples], indent=2) + "\n", encoding="utf-8"
        )
    traffic = request_metrics(
        observations,
        interval_floor_s=1.0 if mode.legacy else settings.crawl.min_host_interval_s,
        concurrency_cap=2 if mode.legacy else settings.crawl.max_host_concurrency,
    )
    traffic.pop("requests")
    checked = check_documents(result, pages)
    expected_paths = {"/robots.txt", *(f"/page/{index:03d}" for index in range(pages))}
    exact_requests = (
        len(observations) == pages + 1 and {s.path for s in observations} == expected_paths
    )
    successful_pages = sum(page.status == "ok" and page.file is not None for page in result.pages)
    report = {
        **asdict(mode),
        "elapsed_s": elapsed,
        "pages_per_minute": successful_pages / elapsed * 60,
        "documents": checked,
        "traffic": {**traffic, "exact_expected_requests": exact_requests},
        "memory": memory_metrics(samples),
        "cache": await cache.stats(),
        "artifacts": str(run_home),
        "passed": checked["documents_passed"] and traffic["caps_passed"] and exact_requests,
    }
    (run_home / "result.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    logger.info(
        "Finished %s: %.2f pages/min, passed=%s",
        mode.name,
        report["pages_per_minute"],
        report["passed"],
    )
    return report


async def tab_memory_probe(home: Path, tabs: int) -> dict[str, object]:
    """Load authored HTML without network traffic to exercise all configured tabs."""
    manager = ChromeManager(BrowserSettings(max_tabs=tabs))
    stopped = asyncio.Event()
    logger.info("Measuring %s simultaneously loaded browser contexts", tabs)
    try:
        async with AsyncExitStack() as contexts:
            for index in range(tabs):
                page = await contexts.enter_async_context(manager.page())
                await page.set_content(page_html(index, 200).decode(), wait_until="load")
                if index % 5 == 0:
                    await page.wait_for_function(
                        "document.getElementById('delayed').textContent.includes('fully rendered')"
                    )
            sampler = asyncio.create_task(sample_memory(manager, stopped))
            try:
                await asyncio.sleep(3)  # A fixed observation window, not a page readiness test.
            finally:
                stopped.set()
                samples = await sampler
    finally:
        await manager.close()
    report = {
        "configured_tabs": tabs,
        "methodology": (
            "Authored benchmark HTML loaded with set_content in isolated browser contexts; "
            "no HTTP requests; sample three seconds after all delayed markers appear."
        ),
        "memory": memory_metrics(samples),
        "passed": bool(samples) and max(sample.active_tabs for sample in samples) == tabs,
    }
    (home / f"memory-probe-tabs{tabs}.json").write_text(
        json.dumps({**report, "raw_samples": [asdict(s) for s in samples]}, indent=2) + "\n",
        encoding="utf-8",
    )
    return report


async def benchmark(home: Path, arguments: Arguments) -> dict[str, object]:
    modes = (
        Mode("sequential_legacy", workers=1, max_tabs=4, legacy=True),
        Mode("parallel_tabs4", workers=8, max_tabs=4),
        Mode("parallel_tabs8", workers=8, max_tabs=8),
    )
    results = []
    if not arguments.memory_only:
        for mode in modes:
            if mode.name in arguments.modes:
                results.append(await run_mode(home, mode, arguments.pages))
    probes = [await tab_memory_probe(home, tabs) for tabs in (4, 8)]
    return {
        "pages_per_run": arguments.pages,
        "artifacts": str(home),
        "methodology": {
            "baseline": (
                "Current crawler with one worker and single-scrape PolicyGate scope: "
                "1s plus 0-0.5s jitter, concurrency cap 2; no adaptive feedback."
            ),
            "parallel": (
                "Current crawler with eight workers and plain shared PolicyGate; "
                "default adaptive crawl settings, fresh SQLite cache per run."
            ),
            "timing": (
                "Includes robots, crawl, extraction and file writes; "
                "excludes about:blank Chrome warmup and shutdown."
            ),
            "site": (
                "200 pages by default; deterministic 50-200ms server latency; every fifth "
                "page has a 600ms inline DOM delay; data favicon, no subresources."
            ),
            "traffic": (
                "Every HTTP request observed by the local server, including robots; "
                "raw monotonic start/end timestamps saved per run."
            ),
        },
        "runs": results,
        "loaded_context_memory": probes,
        "passed": all(result["passed"] for result in (*results, *probes)),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pages", type=int, default=200)
    parser.add_argument("--memory-only", action="store_true")
    parser.add_argument("--trace", action="store_true", help="Record local admission/Chrome timing")
    parser.add_argument(
        "--modes",
        nargs="+",
        choices=("sequential_legacy", "parallel_tabs4", "parallel_tabs8"),
        default=("sequential_legacy", "parallel_tabs4", "parallel_tabs8"),
    )
    arguments = Arguments(**vars(parser.parse_args()))
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    with isolated_home() as home, request_trace(home, arguments.trace):
        logger.info("HEARTH_HOME=%s", home)
        report = asyncio.run(benchmark(home, arguments))
        (home / "result.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        sys.stdout.write(json.dumps(report, indent=2) + "\n")
        if not report["passed"]:
            raise SystemExit(1)


if __name__ == "__main__":
    main()
