"""Read the text of a scanned PDF page on this machine.

Runs inside the PDF parser subprocess, one page at a time. The engine is Apple's Vision
framework, which ships with macOS and is reached through PyObjC (MIT), and on Linux an
installed Tesseract. Without one, pages without a text layer stay empty (docs/DESIGN.md 5).
"""

import importlib.util
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime
from functools import cache
from typing import IO, Any

from hearth.config import paths
from hearth.config.child import child_context
from hearth.config.private_files import private_directory, private_file_opener
from hearth.engine.pdf import tesseract
from hearth.engine.pdf.frame import Bbox
from hearth.engine.pdf.ocr_layout import OcrLine
from hearth.engine.pdf.source import Raster, sample_raster
from hearth.system.locks import try_lock
from hearth.system.spawn import python_executable

# 200 dpi read as well as 300 on the synthetic pages measured (7-14 pt, 72-300 dpi scans).
OCR_DPI = 200
SAMPLE = "hearth reads scanned pages"
_WARM_NICE = 10
_WARM_POLL_S = 0.05  # How often a recognition looks whether the warm-up has ended.
NO_WARM_UP = "_HEARTH_NO_OCR_WARM_UP"  # Set by the tests, for the processes they start.
# The warm-up's page. On 2026-12-24 recognition answered fast but left out whole paragraphs
# while macOS was short of disk, so one line says too little.
WARM_PARAGRAPHS = (
    "The harbour ferry leaves every morning before sunrise\n"
    "and carries mostly bakers, nurses and night porters.",
    "Our orchard produced unusually sweet pears last autumn,\n"
    "although heavy frost damaged several young apricot trees.",
    "Museum curators catalogued forty bronze lanterns found\n"
    "beneath a collapsed warehouse near the eastern canal.",
    "Please return borrowed violins to room seven by Friday\n"
    "so that another student can practise during holidays.",
)
WARM_PAGE = "\n\n".join(WARM_PARAGRAPHS)
logger = logging.getLogger(__name__)


class OcrFailed(RuntimeError):
    """The engine refused the page; the page is returned without text unless `strict`."""


@cache
def unavailable() -> str | None:
    """Why this machine cannot run OCR, or None when it can. Imports nothing heavy."""
    if sys.platform == "linux":
        return None if tesseract.program() else f"run {tesseract.INSTALL}"
    if sys.platform != "darwin":
        return "it needs macOS, or Linux with Tesseract"
    missing = [name for name in ("Vision", "Quartz") if importlib.util.find_spec(name) is None]
    if missing:
        return "pyobjc-framework-Vision is not installed; run uv sync"
    return None


def describe() -> str:
    """One line for hearth doctor: the engine, its version and its languages."""
    if sys.platform == "linux":
        return tesseract.describe()
    import objc  # noqa: PLC0415 - macOS only, loaded when asked
    import Vision  # noqa: PLC0415

    request = Vision.VNRecognizeTextRequest.alloc().init()
    languages, _ = request.supportedRecognitionLanguagesAndReturnError_(None)
    return (
        f"Apple Vision (PyObjC {objc.__version__}, text recognition revision "
        f"{request.revision()}, {len(languages or ())} languages)"
    )


def _image(raster: Raster) -> Any:
    import Quartz  # noqa: PLC0415 - macOS only
    from Foundation import NSData  # noqa: PLC0415

    data = NSData.dataWithBytes_length_(raster.pixels, len(raster.pixels))
    return Quartz.CGImageCreate(
        raster.width,
        raster.height,
        8,
        8,
        raster.stride,
        Quartz.CGColorSpaceCreateDeviceGray(),
        Quartz.kCGImageAlphaNone,
        Quartz.CGDataProviderCreateWithCFData(data),
        None,
        False,
        Quartz.kCGRenderingIntentDefault,
    )


def _box(normal: Any, raster: Raster) -> Bbox:
    # Vision measures from the bottom left in fractions of the image.
    (x, y), (w, h) = normal
    width, height = raster.width / raster.scale, raster.height / raster.scale
    return (x * width, (1 - y - h) * height, (x + w) * width, (1 - y) * height)


def _vision(raster: Raster) -> tuple[OcrLine, ...]:
    import objc  # noqa: PLC0415 - macOS only
    import Vision  # noqa: PLC0415

    with objc.autorelease_pool():
        request = Vision.VNRecognizeTextRequest.alloc().init()
        request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
        request.setUsesLanguageCorrection_(True)
        # Without it Chinese came back as Latin noise; English read the same either way.
        if hasattr(request, "setAutomaticallyDetectsLanguage_"):  # macOS 13 and later
            request.setAutomaticallyDetectsLanguage_(True)
        handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(
            _image(raster), None
        )
        done, error = handler.performRequests_error_([request], None)
        if not done:
            raise OcrFailed(str(error))
        lines = []
        for observation in request.results() or ():
            candidates = observation.topCandidates_(1)
            if candidates:
                best = candidates[0]
                box = _box(observation.boundingBox(), raster)
                lines.append(OcrLine(str(best.string()), box, float(best.confidence())))
        return tuple(lines)


def _tesseract(raster: Raster, timeout_s: float, strict: bool) -> tuple[OcrLine, ...] | None:
    try:
        return tesseract.recognise(raster, timeout_s)
    except (OSError, subprocess.SubprocessError) as exc:
        if strict:
            raise OcrFailed(type(exc).__name__) from None
        logger.warning(
            "OCR refused a %d x %d pixel page: %s", raster.width, raster.height, type(exc).__name__
        )
        return ()


def _warm_up_lock() -> IO[str]:
    """The file a warm-up holds alone and every other recognition on macOS holds shared."""
    folder = private_directory(paths().home / "run")
    return open(folder / "ocr-warm-up.lock", "a", encoding="utf-8", opener=private_file_opener)


def recognise(
    raster: Raster, timeout_s: float, *, strict: bool = False
) -> tuple[OcrLine, ...] | None:
    """Lines in reading order, or None when recognition did not finish within timeout_s.
    A page the engine refuses has no lines, as a blank one; with `strict` it raises OcrFailed.

    On 2026-11-18 a process's first recognition took 30-35 s three times, and longer than
    120 s once, against 0.1-0.6 s a page otherwise, so a page gets its own deadline: the
    worker returns the pages read so far instead of being killed. On 2026-12-03 every
    recognition on the machine timed out for 36 minutes while the system's model compiler
    worked through a queue of requests, and other projects report first-request stalls with
    this API on macOS 27 (sw33tLie/macshot#439). What macOS does there is not established;
    30 fresh processes measured after the queue cleared each answered in under 0.5 s.
    Tesseract starts for each page and takes the same deadline.

    On macOS a warm-up that is running is waited for, within the same limit: asking beside
    it has the model compiled twice, one build after the other (2026-12-24, 57 s for 28 s).
    The lock ends with the process that holds it, however it ends.
    """
    if sys.platform == "linux":
        return _tesseract(raster, timeout_s, strict)
    deadline = time.monotonic() + timeout_s
    with _warm_up_lock() as held:
        while not try_lock(held, shared=True):
            if time.monotonic() >= deadline:
                return None
            time.sleep(_WARM_POLL_S)
        return recognise_now(raster, deadline - time.monotonic(), strict)


def recognise_now(
    raster: Raster, timeout_s: float, strict: bool = False
) -> tuple[OcrLine, ...] | None:
    """Ask Vision at once, on a thread of its own so that the time limit holds."""
    outcome: list[tuple[OcrLine, ...] | BaseException] = []
    finished = threading.Event()

    def work() -> None:
        try:
            outcome.append(_vision(raster))
        except Exception as exc:
            outcome.append(exc)
        finally:
            finished.set()

    # A daemon thread does not hold the worker open once its result is written.
    threading.Thread(target=work, name="pdf-ocr", daemon=True).start()
    if not finished.wait(max(0.0, timeout_s)):
        return None
    result = outcome[0]
    if isinstance(result, OcrFailed) and not strict:
        logger.warning(
            "OCR refused a %d x %d pixel page: %s",
            raster.width,
            raster.height,
            type(result).__name__,
        )
        return ()
    if isinstance(result, BaseException):
        raise result
    return result


def start_warm_up() -> None:
    """Have macOS prepare its recognition model, in a process of its own that exits after.

    macOS compiles the model once per process name and system build (30-50 s, one compilation
    at a time for the whole Mac) and throws the result away when the disk runs short, so the
    daemon asks at every start. With the model there it takes a moment. A worker that runs out
    of time exits, and with it a recognition still loading, so a timed-out read asks too.
    """
    if sys.platform != "darwin" or unavailable() or os.environ.get(NO_WARM_UP):
        return  # Tesseract loads in well under a second.
    try:
        subprocess.Popen(  # noqa: S603 - fixed interpreter and module
            [python_executable(), "-P", "-m", "hearth.engine.pdf.ocr", "300", "warm"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            **child_context(),
        )
    except OSError as exc:
        logger.warning("Could not start the OCR warm-up: %s", type(exc).__name__)


def _check(timeout_s: float) -> dict[str, object]:
    raster = sample_raster(SAMPLE, OCR_DPI)
    started = time.monotonic()
    lines = recognise(raster, timeout_s)
    seconds = round(time.monotonic() - started, 2)
    text = " ".join(line.text for line in lines) if lines is not None else None
    return {"text": text, "seconds": seconds}


def paragraphs_back(lines: tuple[OcrLine, ...]) -> int:
    """How many of the warm-up page's paragraphs were read: at least 4 words of each 5."""
    read = set(re.findall(r"[a-z]+", " ".join(line.text for line in lines).lower()))
    words = (re.findall(r"[a-z]+", paragraph.lower()) for paragraph in WARM_PARAGRAPHS)
    return sum(sum(word in read for word in each) >= 0.8 * len(each) for each in words)


def _log_missing(attempt: int, found: int, lines: int) -> None:
    """One row in the daemon's log: this process is detached and has no logging of its own."""
    row = {
        "time": datetime.now(UTC).isoformat(),
        "operation": "ocr_warm_up",
        "status": "warning",
        "kind": "missing_paragraphs",
        "attempt": attempt,
        "paragraphs": len(WARM_PARAGRAPHS),
        "found": found,
        "lines": lines,
    }
    log = paths().log_file
    try:
        private_directory(log.parent)
        with open(log, "a", encoding="utf-8", newline="\n", opener=private_file_opener) as out:
            out.write(json.dumps(row) + "\n")
    except OSError as exc:
        logger.warning("Could not log the OCR warm-up: %s", type(exc).__name__)


def run_warm_up(timeout_s: float) -> None:
    """The detached warm-up: one at a time, at low priority, tried twice if text is missing."""
    if sys.platform == "darwin":
        os.nice(_WARM_NICE)
    with _warm_up_lock() as held:
        if not try_lock(held):  # A warm-up or a recognition is at it already.
            return
        raster = sample_raster(WARM_PAGE, OCR_DPI)
        for attempt in (1, 2):
            lines = recognise_now(raster, timeout_s)
            if lines is None:
                return
            found = paragraphs_back(lines)
            if found == len(WARM_PARAGRAPHS):
                return
            _log_missing(attempt, found, len(lines))


def sample_check(timeout_s: float) -> tuple[str | None, float]:
    """Recognise the sample line in a fresh process, as a PDF worker would: (text, seconds).

    The text is None when recognition did not finish in time or the process failed.
    """
    command = [python_executable(), "-P", "-m", "hearth.engine.pdf.ocr", str(timeout_s)]
    started = time.monotonic()
    try:
        run = subprocess.run(  # noqa: S603 - fixed interpreter and module
            command,
            capture_output=True,
            text=True,
            timeout=timeout_s + 15,
            check=False,
            **child_context(),
        )
        if run.returncode:
            logger.warning("OCR sample worker exited with status %d", run.returncode)
        result = json.loads(run.stdout.strip().splitlines()[-1])
    except (subprocess.TimeoutExpired, OSError, ValueError, IndexError) as exc:
        logger.warning("OCR sample check failed: %s", type(exc).__name__)
        return None, round(time.monotonic() - started, 2)
    text = result.get("text")
    return (str(text) if text is not None else None), float(result.get("seconds", 0))


if __name__ == "__main__":
    # Recognise the sample line: the warm-up, or hearth doctor's check.
    if sys.argv[2:] == ["warm"]:
        run_warm_up(float(sys.argv[1]))
    else:
        sys.stdout.write(json.dumps(_check(float(sys.argv[1]))) + "\n")
