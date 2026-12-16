"""Only the disposable test driver writes Chrome observations into this per-test timeline."""

import json
import os
from collections.abc import Generator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import pytest

TRACE_ENV = "HEARTH_TEST_TRACE"
WINDOW_CLOSED = (
    "A fixture Chrome window was closed from outside the test; leave the "
    '"Google Chrome for Testing" windows alone while the browser suite runs, and run it again.'
)


def record(path: Path, event: str, **fields: object) -> None:
    row = {"time": datetime.now(UTC).isoformat(timespec="milliseconds"), "source": "pytest"}
    with path.open("a", encoding="utf-8") as output:
        output.write(json.dumps({**row, "event": event, **fields}) + "\n")


@dataclass
class Trace:
    path: Path
    failures: list[pytest.TestReport] = field(default_factory=list)


_TRACE = pytest.StashKey[Trace]()


@pytest.fixture(autouse=True)
def connected_trace(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if request.path.name.startswith("test_connected_"):
        path = tmp_path / "connected-events.jsonl"
        path.touch(mode=0o600)
        request.node.stash[_TRACE] = Trace(path)
        monkeypatch.setenv(TRACE_ENV, str(path))
        record(path, "test-start", test=request.node.nodeid)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(
    item: pytest.Item, call: pytest.CallInfo[None]
) -> Generator[None, pytest.TestReport, pytest.TestReport]:
    report = yield
    trace = item.stash.get(_TRACE, None)
    if trace is None:
        return report
    # The assertion can be in Python while the driver observes a window disappearing.
    if report.when in {
        "call",
        "teardown",
    } and '"event":"unexpected-window-close"' in trace.path.read_text(encoding="utf-8"):
        if not trace.failures:
            if report.failed:
                report.sections.append(("Original test failure", str(report.longrepr)))
            report.outcome = "failed"
            report.longrepr = WINDOW_CLOSED
        elif trace.failures[0].longrepr != WINDOW_CLOSED:
            trace.failures[0].sections.append(("Fixture window", WINDOW_CLOSED))
    if report.failed:
        load = os.getloadavg() if hasattr(os, "getloadavg") else None  # Windows has none.
        record(trace.path, "pytest-failure-report", phase=report.when, load_average=load)
        trace.failures.append(report)
    if report.when == "teardown":
        record(trace.path, "test-end", failed=bool(trace.failures))
        for failure in trace.failures:
            failure.sections.append(
                (f"Connected browser events ({trace.path})", trace.path.read_text(encoding="utf-8"))
            )
    return report
