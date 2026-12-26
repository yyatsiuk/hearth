"""Pages of a PDF as pictures, for an agent that wants to look at what OCR read.

Recognised text loses a stamp, a hand-written note or a table's lines. The page is drawn by
PDFium in a process of its own, as it is read, so that a hung or broken file cannot hold more
than its time.
"""

import io
import json
import logging
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from hearth.config import paths
from hearth.config.child import child_context
from hearth.config.private_files import private_directory, private_file_opener
from hearth.engine.pdf.source import Rejected, opened
from hearth.raw_resource import RawResource
from hearth.system.spawn import python_executable
from hearth.worker_process import scratch_directory

MOST = 2  # Pictures in one reply.
# Models take pictures of up to about this size; a larger one is scaled down before they see it.
LONG_SIDE = 1568
MAX_BYTES = 1_000_000  # One picture; a noisy scan gives up quality to fit.
_QUALITIES = (80, 60, 40)
logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Picture:
    page: int  # Position in the file, from 1.
    width: int
    height: int
    body: bytes = field(repr=False)  # JPEG.


def draw(raw: RawResource, pages: tuple[int, ...], seconds: float) -> tuple[Picture, ...]:
    """The pages that could be drawn within the time; the file's other pages are not touched."""
    if seconds <= 0 or not pages:
        return ()
    root = private_directory(paths().home / "run" / "pdf")
    stop = time.monotonic() + seconds
    with scratch_directory(root) as directory:
        raw.save(directory / "input", opener=private_file_opener)
        command = [python_executable(), "-P", "-m", "hearth.engine.pdf.picture", str(directory)]
        try:
            code = subprocess.run(  # noqa: S603 - fixed interpreter/module, generated local path
                [*command, *map(str, pages)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=max(0.0, stop - time.monotonic()),
                check=False,
                **child_context(),
            ).returncode
        except subprocess.TimeoutExpired:
            logger.warning("Drawing PDF pages ran out of time")
        else:
            if code:
                logger.warning("Drawing PDF pages failed (exit %d)", code)
        return tuple(found for page in pages if (found := _load(directory, page)) is not None)


def _load(directory: Path, page: int) -> Picture | None:
    size = directory / f"{page}.json"  # Written last: without it the picture is not whole.
    try:
        width, height = json.loads(size.read_text(encoding="utf-8"))
        return Picture(page, int(width), int(height), (directory / f"{page}.jpg").read_bytes())
    except (OSError, ValueError):
        return None


def _write(directory: Path, name: str, body: bytes) -> None:
    with open(directory / name, "wb", opener=private_file_opener) as out:
        out.write(body)


def _worker(directory: Path, pages: list[int]) -> None:
    raw = RawResource.load(directory / "input")
    with opened(raw.body) as pdf:
        if isinstance(pdf, Rejected):
            return
        for page in pages:
            if not 1 <= page <= pdf.page_count:
                continue
            image = pdf.image(page - 1, LONG_SIDE)
            for quality in _QUALITIES:
                out = io.BytesIO()
                image.save(out, "JPEG", quality=quality, optimize=True)
                if out.tell() <= MAX_BYTES:
                    break
            _write(directory, f"{page}.jpg", out.getvalue())
            _write(directory, f"{page}.json", json.dumps(image.size).encode())


if __name__ == "__main__":
    _worker(Path(sys.argv[1]), [int(page) for page in sys.argv[2:]])
