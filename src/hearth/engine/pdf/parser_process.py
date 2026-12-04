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
from hearth.text.urls import normalize_url

_FONT_WARNING = re.compile(
    rb"PDF font inspection disabled on page ([1-9][0-9]{0,9}) "
    rb"\(([A-Za-z_][A-Za-z0-9_]{0,79})\); using PDFium glyphs\n?"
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


@contextmanager
def spawn(
    directory: Path, stop: float, first_page: int, *, searching: bool
) -> Iterator[subprocess.Popen[bytes]]:
    command = [
        sys.executable,
        "-P",
        "-m",
        "hearth.engine.pdf.reader",
        str(directory),
        str(stop),
        str(first_page),
        "search" if searching else "window",
    ]
    with (
        open(directory / "stderr.txt", "wb", opener=private_file_opener) as errors,
        subprocess.Popen(  # noqa: S603 - fixed interpreter/module, generated local path
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=errors,
            umask=0o077,  # The parser also writes its result and optional font warning.
            **child_context(),
        ) as process,
    ):
        yield process


def exit_reason(returncode: int, stderr: Path) -> tuple[str, str]:
    """The block kind and one line on why the parser process ended without a document."""
    if returncode < 0:
        try:
            name = signal.Signals(-returncode).name
        except ValueError:
            name = f"signal {-returncode}"
        reason = f"PDF parser was killed by {name}"
        if -returncode == signal.SIGKILL:
            reason += " (the system may be short of memory)"
        return "parser_killed", reason
    lines = stderr.read_text(errors="replace").strip().splitlines() if stderr.is_file() else []
    # The last line of a traceback names the exception and its message.
    last = lines[-1].strip() if lines else f"exit status {returncode}"
    return "invalid_pdf", f"PDF parser failed: {last}"
