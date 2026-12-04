import json
import logging
import sys
from pathlib import Path
from types import TracebackType
from typing import Any

import pytest

from hearth.daemon import __main__ as entry
from hearth.daemon import lifecycle
from hearth.daemon.logging import JsonFormatter


def row(
    message: object,
    args: tuple[object, ...] = (),
    name: str = "hearth.reader",
    exc_info: tuple[type[BaseException], BaseException, TracebackType | None]
    | tuple[None, None, None]
    | None = None,
) -> dict[str, Any]:
    record = logging.LogRecord(name, logging.WARNING, "", 1, message, args, exc_info)
    return json.loads(JsonFormatter().format(record))


@pytest.mark.parametrize(
    "name", ["hearthx", "hearth_foo", "hearth.mcp", "hearth.cli", "hearth.cli.x", "hearth.mcp.x"]
)
def test_only_daemon_logger_names_keep_messages(name: str) -> None:
    assert "message" not in row("sensitive", name=name)


@pytest.mark.parametrize(
    ("address", "expected"),
    [
        (r"https://host.test\private\p?q=secret", "https://host.test/[redacted]"),
        ("https://user:pa/ss@host.test/path", "https://host.test/[redacted]"),
        ("https://user:pa/ss@host.test/path/@private", "https://host.test/[redacted]"),
        ("https://user:123/ss@host.test/path", "https://[redacted]"),
        ("https://host.test/path/@handle?q=x", "https://host.test/[redacted]"),
        ("https://[2001:db8::1]:8080/a", "https://[2001:db8::1]:8080/[redacted]"),
        ("file:///tmp/private/data", "file://[redacted]"),
        ("file://server/share/private", "file://[redacted]"),
        *(
            (f"{scheme}://host.test/private?q=s", f"{scheme}://host.test/[redacted]")
            for scheme in ("ws", "wss", "ftp", "ssh", "custom+1")
        ),
        ("//host.test/p?q=x", "//host.test/[redacted]"),
        ("https%3A%2F%2Fhost.test%2Fp%3Fq%3Ds", "https://host.test/[redacted]"),
        ("%2f%2fhost.test%2fp%3fq%3ds", "//host.test/[redacted]"),
    ],
)
def test_address_keeps_only_origin(address: str, expected: str) -> None:
    assert row("read %s failed", (address,))["message"] == f"read {expected} failed"


def test_ordinary_text_is_unchanged() -> None:
    text = "owner@example.test host.test/p 5%2F7 /tmp/fixture"
    assert row("%s", (text,))["message"] == text


def test_exact_home_prefix_in_all_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    home = Path("/fixture/owner")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    assert row({"event": f"home {home}!"})["event"] == "home ~!"
    sibling = str(home) + "-two"
    assert row("%s %s", (home / "private", sibling))["message"] == f"~/private {sibling}"
    assert row({"event": "sample", "values": [str(home), str(home / "file")]})["values"] == [
        "~",
        "~/file",
    ]


def test_message_limit_includes_marker() -> None:
    assert row("x" * 128)["message"] == "x" * 128
    assert row("x" * 5000)["message"] == "x" * 127 + "…"


def test_traceback_frame_budget_spans_causes() -> None:
    def fail(depth: int) -> None:
        if depth:
            fail(depth - 1)
        raise ValueError("private")

    try:
        fail(20)
    except ValueError as cause:
        try:
            raise RuntimeError("private wrapper") from cause
        except RuntimeError:
            trace = row("failed", exc_info=sys.exc_info())["traceback"]
    assert "RuntimeError" in trace and "ValueError" in trace
    assert sum(line.startswith("  ") for line in trace.splitlines()) == 16
    assert trace.endswith("…") and "private" not in trace


def test_startup_reason_keeps_class_and_stderr_keeps_detail(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def fail(home: Path) -> None:
        raise PermissionError(home / "private-file")

    monkeypatch.setattr(entry, "prepare_home", fail)
    monkeypatch.setattr(entry, "configure_logging", lambda *args: None)
    with pytest.raises(SystemExit):
        entry.main()
    assert caplog.records[-1].msg["reason"] == "PermissionError"
    detail = capsys.readouterr().err.strip()
    assert "private-file" in detail
    layout = lifecycle.paths()
    layout.log_file.parent.mkdir(parents=True, exist_ok=True)
    layout.log_file.write_text(JsonFormatter().format(caplog.records[-1]))
    assert lifecycle._startup_error() == "PermissionError"
    layout.stderr_file.parent.mkdir(parents=True, exist_ok=True)
    layout.stderr_file.write_text(detail)
    assert lifecycle._startup_error() == detail


def test_traceback_limits_exception_groups() -> None:
    group = ExceptionGroup("private", [ValueError("detail") for _ in range(50)])
    trace = row("failed", exc_info=(type(group), group, None))["traceback"].splitlines()
    assert trace == ["ExceptionGroup", *(["ValueError"] * 15), "…"]


def test_structured_message_uses_the_same_address_and_length_limits() -> None:
    message = "file:///private " + "x" * 5000
    assert row({"operation": "diagnostic", "message": message})["message"] == (
        "file://[redacted] " + "x" * 109 + "…"
    )
