"""Read the text of a scanned PDF page with Tesseract, the engine on Linux.

It is a program of its own (Apache-2.0) that every distribution packages. hearth runs it when
it is installed and never installs it. Every language installed beside it is used.
"""

import shutil
import subprocess
from collections import defaultdict
from functools import cache

from hearth.engine.pdf.ocr_layout import OcrLine
from hearth.engine.pdf.source import Raster

INSTALL = (
    "sudo apt install tesseract-ocr (Fedora: sudo dnf install tesseract; "
    "Arch: sudo pacman -S tesseract tesseract-data-eng)"
)
_WORD = "5"  # The level of a row that holds one word; the others hold boxes alone.
_NO_LANGUAGE = {"osd", "equ"}  # Page orientation and formulas, installed beside languages.


def program() -> str | None:
    return shutil.which("tesseract")


def _said(*arguments: str) -> str:
    """What the program prints about itself. Raises OSError or SubprocessError."""
    return subprocess.run(  # noqa: S603 - fixed arguments
        [program() or "tesseract", *arguments],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
        timeout=10,
    ).stdout


@cache
def languages() -> tuple[str, ...]:
    """The installed languages, English first: the engine reads best in its first one."""
    installed = {line.strip() for line in _said("--list-langs").splitlines()[1:]} - _NO_LANGUAGE
    return tuple(sorted(installed - {""}, key=lambda name: (name != "eng", name)))


def describe() -> str:
    version = _said("--version").partition("\n")[0].removeprefix("tesseract").strip()
    return f"Tesseract {version} ({', '.join(languages()) or 'no language installed'})"


def _image(raster: Raster) -> bytes:
    """The page as a PGM file: a short header, then one byte for each pixel."""
    rows = (
        raster.pixels[start : start + raster.width]
        for start in range(0, raster.height * raster.stride, raster.stride)
    )
    return b"P5 %d %d 255\n" % (raster.width, raster.height) + b"".join(rows)


def parse(table: str, scale: float) -> tuple[OcrLine, ...]:
    """Lines in the engine's reading order from its table of words."""
    lines: dict[tuple[str, ...], list[tuple[int, int, int, int, float, str]]] = defaultdict(list)
    for row in table.splitlines()[1:]:
        fields = row.split("\t", 11)
        if len(fields) == 12 and fields[0] == _WORD and fields[11].strip():
            left, top, width, height = map(int, fields[6:10])
            lines[tuple(fields[1:5])].append(
                (left, top, left + width, top + height, float(fields[10]), fields[11].strip())
            )
    return tuple(
        OcrLine(
            " ".join(word[5] for word in words),
            (
                min(word[0] for word in words) / scale,
                min(word[1] for word in words) / scale,
                max(word[2] for word in words) / scale,
                max(word[3] for word in words) / scale,
            ),
            sum(word[4] for word in words) / len(words) / 100,
        )
        for words in lines.values()
    )


def recognise(raster: Raster, timeout_s: float) -> tuple[OcrLine, ...] | None:
    """The page's lines, or None out of time. Raises OSError or SubprocessError."""
    if timeout_s <= 0:
        return None
    dpi = str(round(raster.scale * 72))
    try:
        done = subprocess.run(  # noqa: S603 - fixed arguments, the image on stdin
            [
                program() or "tesseract",
                *("stdin", "stdout", "--dpi", dpi, "-l", "+".join(languages()), "tsv"),
            ],
            input=_image(raster),
            capture_output=True,
            check=True,
            timeout=timeout_s,
        )
    except subprocess.TimeoutExpired:
        return None
    return parse(done.stdout.decode("utf-8", "replace"), raster.scale)
