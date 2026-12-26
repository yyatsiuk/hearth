"""A picture file: the picture an agent looks at, and the text recognised in it.

The file is untrusted, so it is decoded in a process of its own that ends at the call's limit.
The picture is written before recognition starts: a slow first recognition costs the text of
this read, not the picture.
"""

import io
import json
import logging
import subprocess
import sys
import time
import warnings
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hearth.config import paths
from hearth.config.child import child_context
from hearth.config.private_files import private_directory, private_file_opener
from hearth.engine.pdf import ocr
from hearth.engine.pdf.ocr_layout import ocr_blocks
from hearth.engine.pdf.picture import LONG_SIDE, MAX_BYTES
from hearth.engine.pdf.source import Raster
from hearth.raw_resource import RawResource
from hearth.system.spawn import python_executable
from hearth.worker_process import scratch_directory

if TYPE_CHECKING:
    from PIL import Image

MAX_PIXELS = 64_000_000  # A 50-megapixel photo passes; a decompression bomb does not.
_OCR_PIXELS = 12_000_000  # As for a PDF page (source.py).
_READ_S = 30.0
_MARGIN_S = 0.3  # Left of the time for the worker to write and the reply to be made.
_QUALITIES = (80, 60, 40)
_FORMATS = ("PNG", "JPEG", "GIF", "WEBP", "TIFF")
_SIGNATURES = (
    b"\x89PNG\r\n\x1a\n",
    b"\xff\xd8\xff",
    b"GIF87a",
    b"GIF89a",
    b"II*\0",
    b"MM\0*",
    b"II+\0",
    b"MM\0+",
)
_without_ocr = ocr.unavailable
logger = logging.getLogger(__name__)


class Unreadable(ValueError):
    """Why the file was not read as a picture."""


@dataclass(frozen=True, slots=True)
class Read:
    format: str
    width: int  # Of the file.
    height: int
    note: str  # What of the file is shown, when not all of it.
    shown: tuple[int, int]
    jpeg: bytes = field(repr=False)
    text: str | None  # None: nothing was recognised because of `without`.
    without: str = ""


def is_picture(body: bytes) -> bool:
    """By the first bytes: PNG, JPEG, GIF, TIFF or WebP, whatever the server calls it."""
    return body.startswith(_SIGNATURES) or (body[:4] == b"RIFF" and body[8:12] == b"WEBP")


def read(raw: RawResource, deadline: float | None = None) -> Read:
    """Raises Unreadable. `deadline` is on the monotonic clock."""
    stop = min(deadline or float("inf"), time.monotonic() + _READ_S)
    seconds = stop - time.monotonic()
    if seconds <= 0:
        raise Unreadable("No time was left to read the picture")
    unavailable = _without_ocr()
    root = private_directory(paths().home / "run" / "picture")
    with scratch_directory(root) as directory:
        raw.save(directory / "input", opener=private_file_opener)
        command = [
            python_executable(),
            "-P",
            "-m",
            "hearth.engine.pdf.image_file",
            str(directory),
            str(time.time() + seconds - _MARGIN_S),  # Monotonic clocks are not shared.
            "plain" if unavailable else "ocr",
        ]
        try:
            code = subprocess.run(  # noqa: S603 - fixed interpreter/module, generated local path
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=seconds,
                check=False,
                **child_context(),
            ).returncode
        except subprocess.TimeoutExpired:
            logger.warning("Reading a picture ran out of time")
            code = None
        return _result(directory, code, unavailable)


def _result(directory: Path, code: int | None, unavailable: str | None) -> Read:
    found = _json(directory / "picture.json")
    if found is None:
        why = _json(directory / "error.json")
        if why:
            raise Unreadable(why["why"])
        raise Unreadable(
            "The picture was not read within the time limit"
            if code is None
            else f"The picture could not be decoded (exit {code})"
        )
    recognised = _json(directory / "text.json")
    without = f"Text recognition is not available on this machine: {unavailable}."
    if recognised is None and not unavailable:
        ocr.start_warm_up()  # A first recognition can take longer than a call has.
        without = "Text recognition did not finish in time; scrape the address again for it."
    return Read(
        found["format"],
        found["width"],
        found["height"],
        found["note"],
        (found["shown"][0], found["shown"][1]),
        (directory / "picture.jpg").read_bytes(),
        None if recognised is None else recognised["text"],
        "" if recognised is not None else without,
    )


def _json(path: Path) -> dict[str, Any] | None:
    try:
        found: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        return found
    except (OSError, ValueError):
        return None


def _write(path: Path, body: bytes) -> None:
    with open(path, "wb", opener=private_file_opener) as out:
        out.write(body)


def _upright(image: "Image.Image") -> "Image.Image":
    """The first frame as a viewer shows it, in grey or colour, on white where it is clear."""
    from PIL import Image, ImageOps  # noqa: PLC0415 - the worker only

    image = ImageOps.exif_transpose(image)
    if image.mode.startswith(("I", "F")):  # 16 bits and more: Pillow would clip, not scale.
        image = image.convert("I").point(lambda value: value * (1 / 256)).convert("L")
    clear = image.mode in {"RGBA", "LA", "PA"} or "transparency" in image.info
    image = image.convert("RGBA" if clear else "RGB")
    if (over := image.width * image.height / _OCR_PIXELS) > 1:
        image.thumbnail((int(image.width / over**0.5), int(image.height / over**0.5)))
    if clear:
        image = Image.alpha_composite(Image.new("RGBA", image.size, "white"), image)
    return image.convert("RGB")


def _decode(body: bytes) -> tuple["Image.Image", dict[str, object]]:
    from PIL import Image  # noqa: PLC0415 - the worker only

    Image.MAX_IMAGE_PIXELS = None  # The check below is the limit, with the size in its words.
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # A damaged tag is no reason to refuse the file.
        image = Image.open(io.BytesIO(body), formats=_FORMATS)
        width, height = image.size
        if width * height > MAX_PIXELS:
            raise Unreadable(
                f"The picture is {width}x{height} pixels, over the limit of {MAX_PIXELS:,}"
            )
        name = "JPEG" if image.format == "MPO" else str(image.format)
        note = ""
        if name != "JPEG" and getattr(image, "is_animated", False):
            note = "first page only" if name == "TIFF" else "animated, first frame only"
        upright = _upright(image)
    size = upright.size if upright.width < width else (width, height)
    if (width > height) != (size[0] > size[1]):  # Turned as its EXIF tag says.
        width, height = height, width
    return upright, {"format": name, "width": width, "height": height, "note": note}


def _preview(image: "Image.Image") -> tuple[bytes, tuple[int, int]]:
    small = image.copy()
    small.thumbnail((LONG_SIDE, LONG_SIDE))
    for quality in _QUALITIES:
        out = io.BytesIO()
        small.save(out, "JPEG", quality=quality, optimize=True)
        if out.tell() <= MAX_BYTES:
            break
    return out.getvalue(), small.size


def _recognised(image: "Image.Image", seconds: float) -> str | None:
    grey = image.convert("L")
    raster = Raster(grey.tobytes(), grey.width, grey.height, grey.width, ocr.OCR_DPI / 72)
    lines = ocr.recognise(raster, seconds)
    if lines is None:
        return None
    return "\n\n".join(
        "\n".join("".join(span.text for span in line.spans) for line in block.lines)
        for block in ocr_blocks(lines)
    )


def _worker(directory: Path, stop: float, recognise: bool) -> None:
    body = RawResource.load(directory / "input").body
    try:
        image, facts = _decode(body)
        jpeg, shown = _preview(image)
    except Exception as exc:  # decoders raise their own types for damaged files
        why = str(exc) if isinstance(exc, Unreadable) else "The picture could not be decoded"
        _write(directory / "error.json", json.dumps({"why": why}).encode())
        return
    _write(directory / "picture.jpg", jpeg)
    # Written after the picture: with it the picture is whole.
    _write(directory / "picture.json", json.dumps({**facts, "shown": shown}).encode())
    if recognise and (text := _recognised(image, stop - time.time())) is not None:
        _write(directory / "text.json", json.dumps({"text": text}).encode())


if __name__ == "__main__":
    _worker(Path(sys.argv[1]), float(sys.argv[2]), sys.argv[3] == "ocr")
