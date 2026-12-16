"""Manual live benchmark: uv run python -m tests.support.crawl_live.

Crawl exactly up to 40 pages of https://docs.python.org/3/library/ with robots enabled.
Uses normal Engine/PolicyGate/SiteReader paths, an isolated short /tmp HEARTH_HOME,
and a machine-policy concurrency cap of two. Artifacts stay in that home, not the repo.
Timing excludes owned-Chrome about:blank warmup and shutdown. Request observations are
client-side Playwright events/resource timings, never remote server measurements.
"""

import argparse
import asyncio
import json
import logging
import os
import sys
import tempfile
import time
from collections import Counter
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import asdict, dataclass, replace
from itertools import pairwise
from pathlib import Path
from urllib.parse import urlsplit

from playwright.async_api import Error, Page, ProxySettings, Request

from hearth.config import BrowserSettings, Settings
from hearth.crawl.run import CrawlContext, SiteReader, crawl_site
from hearth.engine import Engine
from hearth.engine.browser.driver import ChromeManager
from hearth.models import CrawlOptions, CrawlResult
from hearth.policy.gate import PolicyGate
from hearth.ports import Admission

logger = logging.getLogger(__name__)
ROOT = "https://docs.python.org/3/library/"
PAGE_LIMIT = 40
HOST_CAP = 2
INTERVAL_FLOOR_S = 0.25


@dataclass(frozen=True)
class AdmissionSample:
    url: str
    started_s: float
    finished_s: float | None
    active: int
    concurrency_limit: int
    interval_s: float


class ObservedGate(PolicyGate):
    def __init__(self, settings: Settings) -> None:
        super().__init__(settings)
        self.samples: list[AdmissionSample] = []
        self.delays: dict[str, float] = {}

    def set_crawl_delay(self, url: str, delay: float) -> None:
        super().set_crawl_delay(url, delay)
        self.delays[url] = delay

    @asynccontextmanager
    async def slot(self, url: str) -> AsyncIterator[Admission]:
        async with super().slot(url) as admission:
            if not admission.allowed:
                yield admission
                return
            host = urlsplit(url).hostname
            assert host is not None
            limit, interval = self._limits(host)
            index = len(self.samples)
            self.samples.append(
                AdmissionSample(
                    url, self._last_start[host], None, self._active[host], limit, interval
                )
            )
            try:
                yield admission
            finally:
                self.samples[index] = replace(self.samples[index], finished_s=time.monotonic())


@dataclass(frozen=True)
class NavigationSample:
    url: str
    observed_start_s: float
    observed_finish_s: float | None = None
    browser_start_epoch_ms: float | None = None
    request_start_offset_ms: float | None = None
    response_end_offset_ms: float | None = None
    failure: str | None = None


class ObservedChrome(ChromeManager):
    def __init__(self, settings: BrowserSettings) -> None:
        super().__init__(settings, proxied=True)
        self.samples: list[NavigationSample] = []
        self.unclassified_navigations: list[str] = []

    @asynccontextmanager
    async def page(self, *, proxy: ProxySettings | None = None) -> AsyncIterator[Page]:
        async with super().page(proxy=proxy) as page:
            observed: dict[Request, int] = {}

            def started(request: Request) -> None:
                if not request.is_navigation_request():
                    return
                try:
                    if request.frame != page.main_frame:
                        return
                except Error:
                    self.unclassified_navigations.append(request.url)
                    return
                observed[request] = len(self.samples)
                self.samples.append(NavigationSample(request.url, time.monotonic()))

            def finished(request: Request) -> None:
                index = observed.pop(request, None)
                if index is None:
                    return
                timing = request.timing
                self.samples[index] = replace(
                    self.samples[index],
                    observed_finish_s=time.monotonic(),
                    browser_start_epoch_ms=timing["startTime"],
                    request_start_offset_ms=timing["requestStart"],
                    response_end_offset_ms=timing["responseEnd"],
                    failure=request.failure,
                )

            # Public Playwright events only: no route, request, user-agent or page changes.
            context = page.context
            context.on("request", started)
            context.on("requestfinished", finished)
            context.on("requestfailed", finished)
            try:
                yield page
            finally:
                context.remove_listener("request", started)
                context.remove_listener("requestfinished", finished)
                context.remove_listener("requestfailed", finished)


@contextmanager
def isolated_home() -> Iterator[Path]:
    home = Path(tempfile.mkdtemp(prefix="ht-live-", dir="/tmp"))
    host_policy = (
        '[[policy]]\nhost = "docs.python.org"\n'
        f"max_concurrency = {HOST_CAP}\nmin_interval_s = {INTERVAL_FLOOR_S}\n"
    )
    (home / "policy.toml").write_text(host_policy, encoding="utf-8")
    (home / "config.toml").write_text(
        "[crawl]\nworkers = 8\nmax_host_concurrency = 4\nmin_host_interval_s = 0.25\n\n"
        + host_policy,
        encoding="utf-8",
    )
    previous = {key: value for key, value in os.environ.items() if key.startswith("HEARTH_")}
    for key in previous:
        del os.environ[key]
    os.environ.update(HEARTH_HOME=str(home), HEARTH_POLICY_FILE=str(home / "policy.toml"))
    try:
        yield home
    finally:
        for key in tuple(os.environ):
            if key.startswith("HEARTH_"):
                del os.environ[key]
        os.environ.update(previous)


def start_metrics(starts: list[float]) -> dict[str, object]:
    ordered = sorted(starts)
    gaps = [later - earlier for earlier, later in pairwise(ordered)]
    span = ordered[-1] - ordered[0] if len(ordered) > 1 else 0
    return {
        "requests": len(ordered),
        "minimum_start_gap_s": min(gaps, default=None),
        "mean_starts_per_second": (len(ordered) - 1) / span if span > 0 else None,
    }


def admission_metrics(gate: ObservedGate) -> dict[str, object]:
    samples = sorted(gate.samples, key=lambda sample: sample.started_s)
    violations = [
        asdict(later)
        for earlier, later in pairwise(samples)
        if urlsplit(earlier.url).hostname == urlsplit(later.url).hostname
        and later.started_s - earlier.started_s + 1e-6 < later.interval_s
    ]
    peak = max((sample.active for sample in samples), default=0)
    return {
        "scope": "PolicyGate admissions for page scrapes and robots; excludes browser subresources",
        **start_metrics([sample.started_s for sample in samples]),
        "peak_active_slots": peak,
        "host_concurrency_cap": HOST_CAP,
        "configured_interval_floor_s": INTERVAL_FLOOR_S,
        "robots_crawl_delays": gate.delays,
        "spacing_violations": violations,
        "caps_passed": (
            not violations
            and peak <= HOST_CAP
            and all(sample.active <= sample.concurrency_limit for sample in samples)
        ),
        "samples": [asdict(sample) for sample in samples],
    }


def navigation_metrics(browser: ObservedChrome) -> dict[str, object]:
    starts = [
        (sample.browser_start_epoch_ms + sample.request_start_offset_ms) / 1000
        for sample in browser.samples
        if sample.browser_start_epoch_ms is not None
        and sample.browser_start_epoch_ms > 0
        and sample.request_start_offset_ms is not None
        and sample.request_start_offset_ms >= 0
    ]
    events = sorted(
        event
        for sample in browser.samples
        for event in (
            (sample.observed_start_s, 1),
            (sample.observed_finish_s or time.monotonic(), -1),
        )
    )
    active = peak = 0
    for _, change in events:
        active += change
        peak = max(peak, active)
    return {
        "scope": (
            "Main-frame navigation only, observed at the client. Browser requestStart timing "
            "includes redirects and excludes robots/subresources; not server arrival timing."
        ),
        "browser_request_start": start_metrics(starts),
        "client_request_events": start_metrics(
            [sample.observed_start_s for sample in browser.samples]
        ),
        "peak_overlapping_client_navigation_events": peak,
        "unclassified_navigations": browser.unclassified_navigations,
        "unfinished_observations": sum(s.observed_finish_s is None for s in browser.samples),
        "samples": [asdict(sample) for sample in browser.samples],
    }


def progress_logger(started: float) -> Callable[[CrawlResult], None]:
    reported = 0

    def progress(result: CrawlResult) -> None:
        nonlocal reported
        completed = len(result.pages)
        if completed >= reported + 10 or result.done:
            logger.info(
                "Python docs: %s/%s pages, elapsed=%.1fs, statuses=%s",
                completed,
                PAGE_LIMIT,
                time.monotonic() - started,
                dict(Counter(page.status for page in result.pages)),
            )
            reported = completed

    return progress


async def benchmark(home: Path) -> dict[str, object]:
    settings = Settings()
    gate = ObservedGate(settings)
    reader = SiteReader(gate=gate)
    browser = ObservedChrome(settings.browser)
    try:
        async with Engine(settings, gate=gate, browser=browser) as engine:
            async with browser.page():
                pass  # Warm only owned Chrome; no remote request or scheduler warmup.
            started = time.monotonic()
            async with asyncio.timeout(600):
                result = await crawl_site(
                    engine,
                    ROOT,
                    home / "pages",
                    CrawlOptions(
                        limit=PAGE_LIMIT,
                        max_depth=2,
                        include=("/3/library/*",),
                        respect_robots=True,
                    ),
                    context=CrawlContext(
                        reader=reader,
                        roots=(home,),
                        workers=settings.crawl.workers,
                        progress=progress_logger(started),
                    ),
                )
            elapsed = time.monotonic() - started
    finally:
        await reader.close()
        (home / "admissions.json").write_text(
            json.dumps(admission_metrics(gate), indent=2) + "\n", encoding="utf-8"
        )
        (home / "navigations.json").write_text(
            json.dumps(navigation_metrics(browser), indent=2) + "\n", encoding="utf-8"
        )
    statuses = dict(Counter(page.status for page in result.pages))
    traffic = admission_metrics(gate)
    return {
        "root": ROOT,
        "include": "/3/library/*",
        "limit": PAGE_LIMIT,
        "max_depth": 2,
        "respect_robots": True,
        "workers": settings.crawl.workers,
        "initial_adaptive_interval_s": 0.5,
        "initial_host_concurrency": 2,
        "max_tabs": settings.browser.max_tabs,
        "timing": "Includes robots, fetching, extraction and output; excludes Chrome warmup/close",
        "elapsed_s": elapsed,
        "pages_per_minute": len(result.pages) * 60 / elapsed,
        "pages": len(result.pages),
        "statuses": statuses,
        "page_results": [page.model_dump(mode="json") for page in result.pages],
        "admissions": {key: value for key, value in traffic.items() if key != "samples"},
        "navigation": {
            key: value for key, value in navigation_metrics(browser).items() if key != "samples"
        },
        "artifacts": str(home),
        "passed": (
            result.done
            and len(result.pages) == PAGE_LIMIT
            and statuses == {"ok": PAGE_LIMIT}
            and traffic["caps_passed"]
        ),
    }


def main() -> None:
    argparse.ArgumentParser(description=__doc__).parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    with isolated_home() as home:
        logger.info("HEARTH_HOME=%s", home)
        try:
            report = asyncio.run(benchmark(home))
        except Exception as exc:
            report = {"passed": False, "artifacts": str(home), "error": type(exc).__name__}
            logger.exception("Live benchmark failed; observations retained in %s", home)
        result_path = home / "result.json"
        result_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        logger.info("Result: %s", result_path)
        sys.stdout.write(json.dumps(report, indent=2) + "\n")
        if not report["passed"]:
            raise SystemExit(1)


if __name__ == "__main__":
    main()
