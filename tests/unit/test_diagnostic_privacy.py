import json
import logging
import sys
from collections.abc import Iterator
from pathlib import Path, PureWindowsPath
from types import TracebackType
from typing import Any

import pytest

from hearth.daemon import __main__ as entry
from hearth.daemon import lifecycle, log_privacy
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
    private, file = Path("~/private"), Path("~/file")  # with this system's separator
    assert row("%s %s", (str(home / "private"), sibling))["message"] == f"{private} {sibling}"
    assert row({"event": "sample", "values": [str(home), str(home / "file")]})["values"] == [
        "~",
        str(file),
    ]


@pytest.fixture
def windows_home(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    home = r"C:\Users\Jane Example"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: PureWindowsPath(home)))
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(log_privacy, "short_path", {home: r"C:\Users\JANEEX~1"}.__getitem__)
    log_privacy._windows_home.cache_clear()
    yield home
    log_privacy._windows_home.cache_clear()


@pytest.mark.parametrize(
    ("path", "written"),
    [
        (r"C:\Users\Jane Example\a.txt", r"~\a.txt"),
        ("C:/Users/Jane Example/a.txt", "~/a.txt"),
        (r"c:\users\jane example\a.txt", r"~\a.txt"),
        (r"C:\Users\JANEEX~1\AppData\Local\Temp", r"~\AppData\Local\Temp"),
        ("c:/users/janeex~1/AppData", "~/AppData"),
        (r"\\?\C:\Users\Jane Example\a.txt", r"\\?\~\a.txt"),
    ],
)
def test_windows_home_is_abbreviated_in_every_spelling(
    windows_home: str, path: str, written: str
) -> None:
    for spell in (str, repr, json.dumps, lambda text: json.dumps(json.dumps(text))):
        record = logging.LogRecord("hearth.x", logging.INFO, "", 1, "in %s", (spell(path),), None)
        line = JsonFormatter().format(record)
        assert json.loads(line)["message"] == f"in {spell(written)}"
        assert "jane" not in line.lower()
        assert row({"path": spell(path)})["path"] == spell(written)
    # The physical row is cleaned as well, for what reaches it by another way.
    assert row("skipped", name=f"dependency.{path}")["logger"] == f"dependency.{written}"


@pytest.mark.parametrize("sibling", ["Jane Example-old", "Jane Example.CORP", "JANEEX~12", "Jane"])
def test_windows_folders_beside_the_home_keep_their_names(windows_home: str, sibling: str) -> None:
    path = rf"C:\Users\{sibling}\a.txt"
    assert row("%s", (path,))["message"] == path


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
    layout.log_file.write_text(JsonFormatter().format(caplog.records[-1]), encoding="utf-8")
    assert lifecycle._startup_error() == "PermissionError"
    layout.stderr_file.parent.mkdir(parents=True, exist_ok=True)
    layout.stderr_file.write_text(detail, encoding="utf-8")
    assert lifecycle._startup_error() == detail


def test_traceback_limits_exception_groups() -> None:
    group = ExceptionGroup("private", [ValueError("detail") for _ in range(50)])
    trace = row("failed", exc_info=(type(group), group, None))["traceback"].splitlines()
    assert trace == ["ExceptionGroup", *(["ValueError"] * 15), "…"]


def test_structured_message_uses_the_same_address_and_length_limits() -> None:
    message = "at file:///private " + "x" * 5000
    assert row({"operation": "diagnostic", "message": message})["message"] == (
        "at file://[redacted] " + "x" * 106 + "…"
    )


@pytest.mark.parametrize("space", [" ", "\t", "\n"])
@pytest.mark.parametrize("prefix", ["https://", "//", "https%3A%2F%2F"])
def test_whole_address_argument_ends_at_the_argument_boundary(prefix: str, space: str) -> None:
    address = f"{prefix}example.com/my{space}file.pdf?token=secret"
    origin = "//" if prefix == "//" else "https://"
    assert row("PDF parser failed for %s (exit %d)", (address, 1))["message"] == (
        f"PDF parser failed for {origin}example.com/[redacted] (exit 1)"
    )


def test_log_mapping_keeps_ordinary_http_text_and_uses_safe_address_values() -> None:
    values = {"url": "https://example.com/a b?secret", "note": "http status", "code": 404}
    assert row("%(note)s %(code)d for %(url)s", (values,))["message"] == (
        "http status 404 for https://example.com/[redacted]"
    )
    assert values["url"].endswith("a b?secret")


def test_structured_fields_clean_string_leaves_without_changing_the_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: Path("/fixture/owner")))
    fields = {
        "reason": "Address https://h.test/private/p?q=x failed",
        "more": [
            {"source": "ftp://h.test/my file?token=secret", "path": "/fixture/owner/output"},
            ("x" * 200, 17, None),
        ],
    }
    result = row(fields)
    assert result["reason"] == "Address https://h.test/[redacted] failed"
    assert result["more"] == [
        {"source": "ftp://h.test/[redacted]", "path": "~/output"},
        ["x" * 127 + "…", 17, None],
    ]
    assert "/private/p" in fields["reason"] and len(fields["more"][1][0]) == 200


def test_structured_origin_with_a_space_in_userinfo_keeps_only_host() -> None:
    assert row({"source": "https://private name@h.test/path"})["source"] == (
        "https://h.test/[redacted]"
    )


def test_structured_home_is_abbreviated_before_the_length_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: Path("/fixture/owner")))
    assert row({"detail": "/fixture/owner/" + "x" * 123})["detail"] == "~/" + "x" * 123


@pytest.mark.parametrize("named", [False, True])
def test_non_string_arguments_are_cleaned_before_interpolation(named: bool) -> None:
    class Address:
        def __str__(self) -> str:
            return "https://docs.example/private file?query=lookup"

    args = (ValueError("private failure"), Path("/private/file"), Address(), 13)
    if named:
        message = row(
            "%(err)s %(path)s %(url)s %(count)04d",
            (dict(zip(("err", "path", "url", "count"), args, strict=True)),),
        )
    else:
        message = row("%s %s %s %04d", args)
    assert message["message"] == "ValueError [path] https://docs.example/[redacted] 0013"


def test_container_arguments_hide_their_members_before_rendering() -> None:
    values = [
        ValueError("private failure"),
        Path("private file"),
        "https://docs.example/a b?private",
    ]
    message = row("read %s", (values,))["message"]
    assert "private" not in message
    assert all(label in message for label in ("ValueError", "[path]", "https://docs.example/"))


def test_structured_keys_are_cleaned_at_every_depth() -> None:
    source = {"https://docs.example/private path?lookup": [{"token " + "x" * 150: 4}]}
    result = row(source)
    result.pop("time")
    assert result == {"https://docs.example/[redacted]": [{"token " + "x" * 121 + "…": 4}]}
    assert "https://docs.example/private path?lookup" in source
    compound = (Path("/private/file"), ValueError("private failure"))
    key_row = row({"nested": {compound: 4}})
    assert "private" not in str(key_row["nested"])
    assert "[path]" in str(key_row["nested"]) and "ValueError" in str(key_row["nested"])


def test_json_line_escapes_display_controls_and_preserves_unicode() -> None:
    controls = "".join(
        map(chr, [*range(0x80, 0xA0), *range(0x2028, 0x202F), *range(0x2066, 0x206A)])
    )
    message = "café\t" + controls
    record = logging.LogRecord("hearth.reader", logging.WARNING, "", 0, message, (), None)
    encoded = JsonFormatter().format(record)
    assert all(c not in encoded for c in controls) and "café" in encoded
    assert json.loads(encoded)["message"] == message


def test_home_is_abbreviated_in_formatter_generated_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    home = Path('/fixture/quote"home')
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    assert row("skipped", name=f"dependency.{home}/reader")["logger"] == "dependency.~/reader"


def test_cleaning_keeps_json_scalar_key_spelling() -> None:
    assert row({"counts": {None: 4, True: 2, 3: 1}})["counts"] == {"null": 4, "true": 2, "3": 1}
