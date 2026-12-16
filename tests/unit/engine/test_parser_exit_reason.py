from pathlib import Path

import pytest

from hearth.engine.pdf.parser_process import exit_reason
from tests.support.platform import posix_processes


@pytest.mark.parametrize(
    ("code", "words"),
    [
        (0xC0000005, "an access violation"),
        (0xC0000017, "short of memory"),
        (0xC00000FD, "a stack overflow"),
        (0xC0000999, "Windows error 0xC0000999"),
    ],
)
def test_a_windows_crash_is_a_killed_parser_not_an_invalid_pdf(
    code: int, words: str, tmp_path: Path
) -> None:
    kind, reason = exit_reason(code, tmp_path / "stderr.txt")
    assert kind == "parser_killed"
    assert words in reason
    assert "invalid" not in reason


def test_an_ordinary_failure_still_names_the_exception(tmp_path: Path) -> None:
    stderr = tmp_path / "stderr.txt"
    stderr.write_text("Traceback\nValueError: bad xref é\n", encoding="utf-8")
    assert exit_reason(1, stderr) == ("invalid_pdf", "PDF parser failed: ValueError: bad xref é")


@posix_processes
def test_a_signal_is_still_named(tmp_path: Path) -> None:
    kind, reason = exit_reason(-9, tmp_path / "missing")
    assert kind == "parser_killed"
    assert "SIGKILL" in reason
