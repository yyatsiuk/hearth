"""On Windows a piped `hearth` command writes UTF-8, not the ANSI code page."""

import io

import pytest

from hearth.cli import common


def _pipe() -> io.TextIOWrapper:
    return io.TextIOWrapper(io.BytesIO(), encoding="cp1252", newline="\r\n")


def test_windows_streams_are_reconfigured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(common.sys, "platform", "win32")
    out, err = _pipe(), _pipe()
    common.use_utf8_streams((out, err, None))
    for stream in (out, err):
        stream.write("ж✓\n")
        stream.flush()
        assert stream.buffer.getvalue() == "ж✓\n".encode()  # type: ignore[attr-defined]


def test_other_systems_are_left_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(common.sys, "platform", "linux")
    stream = _pipe()
    common.use_utf8_streams((stream,))
    assert stream.encoding == "cp1252"


def test_the_console_script_reconfigures_before_it_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    monkeypatch.setattr(common, "use_utf8_streams", lambda: seen.append("streams"))
    with pytest.raises(SystemExit):
        common.app(["--version"])
    assert seen == ["streams"]
