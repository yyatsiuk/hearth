"""A private, per-test timeline for the disposable connected Chrome fixture."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Generator, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import pytest

from hearth.connected_browser import install as staging
from hearth.connected_browser.protocol import EXTENSION_ID
from tests.support.connected_extension_trace import traced_assets

TRACE_ENV = "HEARTH_TEST_TRACE"
_MARKER = "HEARTH_FIXTURE_EVENT "
_WORKER_SOURCE = f"chrome-extension://{EXTENSION_ID}/fixture-worker-trace.js"
_EVENTS = {
    "worker_start",
    "native_port_requested",
    "native_port_reply",
    "native_port_disconnect",
    "one_shot_requested",
    "one_shot_settled",
    "update_decision",
    "runtime_reload",
    "update_notice",
    "owned_tab_created",
    "tab_remove_requested",
    "debugger_detach",
    "read_cancel",
    "read_result",
}


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def record(path: Path, event: str, **fields: object) -> None:
    with path.open("a", encoding="utf-8") as out:
        out.write(json.dumps({"time": _now(), "source": "pytest", "event": event, **fields}) + "\n")


def _worker_record(line: str) -> dict[str, object] | None:
    # Chrome also logs page console messages. Accept only the fixture observer script
    # and its explicit fields; raw browser logs and raw URLs never enter a failure report.
    _, found, payload = line.partition(_MARKER)
    if not found or _WORKER_SOURCE not in payload:
        return None
    try:
        obj, end = json.JSONDecoder().raw_decode(payload)
    except ValueError:
        return None
    if not re.fullmatch(r'", source: ' + re.escape(_WORKER_SOURCE) + r" \(\d+\)\s*", payload[end:]):
        return None
    if (
        not isinstance(obj, dict)
        or obj.get("source") != "worker"
        or obj.get("event") not in _EVENTS
    ):
        return None
    if not isinstance(obj.get("time"), str) or not re.fullmatch(r"[\dTZ.:-]{20,30}", obj["time"]):
        return None
    result = {key: obj[key] for key in ("time", "source", "event")}
    if isinstance(obj.get("closing"), bool):
        result["closing"] = obj["closing"]
    for key in ("epoch_ms", "port", "tab"):
        if type(obj.get(key)) in (int, float):
            result[key] = obj[key]
    for key in ("reason", "kind"):
        if isinstance(obj.get(key), str) and re.fullmatch("[a-z_]{1,40}", obj[key]):
            result[key] = obj[key]
    for key in ("running", "manifest", "staged", "attempted"):
        if key in obj and (obj[key] is None or re.fullmatch(r"[a-f0-9]{64}|legacy", str(obj[key]))):
            result[key] = obj[key]
    return result


def _finish(path: Path) -> str:
    events = []
    for line in path.read_text().splitlines():
        try:
            events.append(json.loads(line))
        except ValueError:
            # A killed driver may leave a partial final write. Keep the other evidence.
            events.append({"time": _now(), "source": "pytest", "event": "incomplete-record"})
    pids = {row["session"]: row["pid"] for row in events if row["event"] == "chrome-start"}
    closed = {row["session"] for row in events if row["event"] == "chrome-end"}
    for session in pids.keys() - closed:
        # A driver can die before writing its final event. Independently check the
        # recorded PID after the profile and its cleanup fixture have finished.
        pid = pids[session]
        try:
            os.kill(pid, 0)
            present = True
        except ProcessLookupError:
            present = False
        events.append(
            {
                "time": _now(),
                "source": "pytest",
                "event": "chrome-final-pid-check",
                "session": session,
                "pid": pid,
                "present": present,
            }
        )
    for log in sorted(path.parent.glob("connected-chrome-*.log")):
        session = log.stem.removeprefix("connected-chrome-")
        try:
            with log.open(errors="replace") as stream:
                for line in stream:
                    if (row := _worker_record(line)) is not None:
                        events.append({**row, "session": session, "pid": pids.get(session)})
        finally:
            log.unlink(missing_ok=True)
    events.sort(key=lambda row: row["time"].replace("Z", "+00:00"))
    result = "\n".join(json.dumps(row, separators=(",", ":")) for row in events)
    path.write_text(result + "\n")
    return result


@dataclass
class Trace:
    path: Path
    failures: list[pytest.TestReport] = field(default_factory=list)


_TRACE = pytest.StashKey[Trace]()


@pytest.fixture(autouse=True)
def connected_trace(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    if not request.path.name.startswith("test_connected_"):
        yield
        return
    path = tmp_path / "connected-events.jsonl"
    path.touch(mode=0o600)
    request.node.stash[_TRACE] = Trace(path)
    monkeypatch.setenv(TRACE_ENV, str(path))
    record(path, "test-start", test=request.node.nodeid)
    monkeypatch.setattr(
        staging,
        "EXTENSION_ASSETS",
        traced_assets(staging.EXTENSION_ASSETS, tmp_path / "trace-assets"),
    )
    yield


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(
    item: pytest.Item, call: pytest.CallInfo[None]
) -> Generator[None, pytest.TestReport, pytest.TestReport]:
    report = yield
    trace = item.stash.get(_TRACE, None)
    if trace is not None:
        if report.failed:
            record(
                trace.path, "pytest-failure-report", phase=report.when, load_average=os.getloadavg()
            )
            trace.failures.append(report)
        if report.when == "teardown":
            # A yielded profile fixture closes Chrome after the call report was made.
            # Include that final PID and distinguish teardown closes from assertion-time events.
            record(trace.path, "test-end", failed=bool(trace.failures))
            result = _finish(trace.path)
            for failure in trace.failures:
                failure.sections.append((f"Connected browser events ({trace.path})", result))
    return report
