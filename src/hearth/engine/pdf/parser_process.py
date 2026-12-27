"""The isolated PDF parser process and the one diagnostic it can relay to the daemon."""

import logging
import re
import signal
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from hearth.config.child import child_context
from hearth.config.private_files import private_file_opener
from hearth.system.spawn import python_executable
from hearth.text.urls import normalize_url

# Windows reports a crashed process by its NTSTATUS code, as a large positive exit code.
_CRASHES = {
    0xC0000005: "an access violation",
    0xC0000017: "no memory left (the system may be short of memory)",
    0xC00000FD: "a stack overflow",
    0xC0000374: "heap corruption",
    0xC0000409: "a fail-fast error",
}
_NTSTATUS_ERROR = 0xC0000000

PIPED = "--piped"  # The parser's one argument when its file and its result go through pipes.

_FONT_WARNING = re.compile(
    rb"PDF font inspection disabled on page ([1-9][0-9]{0,9}) "
    rb"\(([A-Za-z_][A-Za-z0-9_]{0,79})\); using PDFium glyphs(?:\r?\n)?"
)


def diagnostic_host(url: str) -> str:
    try:
        return urlsplit(normalize_url(url)).hostname or ""
    except ValueError:
        # Malformed authorities can include a path or partial credentials.
        return ""


def log_font_warning(directory: Path, logger: logging.Logger) -> None:
    notice = directory / "font-warning.txt"
    if notice.is_file():
        with notice.open("rb") as stream:
            match = _FONT_WARNING.fullmatch(stream.read(256))
        if match:
            logger.warning(
                "PDF font inspection disabled on page %d (%s); using PDFium glyphs",
                int(match[1]),
                match[2].decode("ascii"),
            )
        else:
            logger.warning("Unrecognized PDF worker font warning")


_parsing: set[Path] = set()  # The folder of every PDF this process has parsed right now.


@contextmanager
def counted(directory: Path) -> Iterator[int]:
    """How many other PDFs are being parsed; this one counts for them until the block ends."""
    _parsing.add(directory)
    try:
        yield len(_parsing) - 1
    finally:
        _parsing.discard(directory)


@contextmanager
def spawn(
    directory: Path, stop: float, first_page: int, *, searching: bool, shown: int | None
) -> Iterator[subprocess.Popen[bytes]]:
    command = [
        python_executable(),
        "-P",
        "-m",
        "hearth.engine.pdf.reader",
        str(directory),
        str(stop),
        str(first_page),
        "search" if searching else "window",
        *([str(shown)] if shown is not None else []),
    ]
    with (
        open(directory / "stderr.txt", "wb", opener=private_file_opener) as errors,
        subprocess.Popen(  # noqa: S603 - fixed interpreter/module, generated local path
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=errors,
            # The parser also writes its result and optional font warning. Windows has no umask:
            # the folder's access list already keeps what is made inside it private.
            umask=-1 if sys.platform == "win32" else 0o077,
            **child_context(),
        ) as process,
    ):
        yield process


def piped(task: bytes, body: bytes, seconds: float) -> tuple[int, bytes]:
    """The parser's exit code and result for a file that must not be written to disk: the task
    (one line) and the file go in by a pipe, the document comes out by another. Raises
    TimeoutExpired once the parser has been killed."""
    done = subprocess.run(  # noqa: S603 - fixed interpreter/module
        [python_executable(), "-P", "-m", "hearth.engine.pdf.reader", PIPED],
        input=b"".join((task, b"\n", body)),
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=max(0.0, seconds),
        check=False,
        **child_context(),
    )
    return done.returncode, done.stdout


def _signal_reason(number: int) -> str:
    if sys.platform == "win32":
        raise NotImplementedError("Windows reports no signals")
    try:
        name = signal.Signals(number).name
    except ValueError:
        name = f"signal {number}"
    reason = f"PDF parser was killed by {name}"
    if number == signal.SIGKILL:
        reason += " (the system may be short of memory)"
    return reason


def _crash_reason(returncode: int) -> str | None:
    if returncode < _NTSTATUS_ERROR:
        return None
    what = _CRASHES.get(returncode, f"Windows error 0x{returncode:08X}")
    return f"PDF parser was killed after {what}"


def exit_reason(returncode: int, stderr: Path) -> tuple[str, str]:
    """The block kind and one line on why the parser process ended without a document."""
    if returncode < 0:
        return "parser_killed", _signal_reason(-returncode)
    if crash := _crash_reason(returncode):
        return "parser_killed", crash
    lines = (
        stderr.read_text(encoding="utf-8", errors="replace").strip().splitlines()
        if stderr.is_file()
        else []
    )
    # The last line of a traceback names the exception and its message.
    last = lines[-1].strip() if lines else f"exit status {returncode}"
    return "invalid_pdf", f"PDF parser failed: {last}"
