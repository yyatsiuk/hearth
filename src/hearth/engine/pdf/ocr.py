"""Read the text of a scanned PDF page on this machine.

Runs inside the PDF parser subprocess, one page at a time. The engine is Apple's Vision
framework, which ships with macOS and is reached through PyObjC (MIT), and on Linux an
installed Tesseract. Without one, pages without a text layer stay empty (docs/DESIGN.md 5).
"""

import importlib.util
import json
import logging
import subprocess
import sys
import threading
import time
from functools import cache
from typing import Any

from hearth.config import paths
from hearth.config.child import child_context
from hearth.config.private_files import private_directory
from hearth.engine.pdf import tesseract
from hearth.engine.pdf.frame import Bbox
from hearth.engine.pdf.ocr_layout import OcrLine
from hearth.engine.pdf.source import Raster, sample_raster
from hearth.system.spawn import python_executable

# 200 dpi read as well as 300 on the synthetic pages measured (7-14 pt, 72-300 dpi scans).
OCR_DPI = 200
SAMPLE = "hearth reads scanned pages"
_WARM_GAP_S = 180  # One warm-up at a time: a slow first recognition took 30-35 s.
logger = logging.getLogger(__name__)


class OcrFailed(RuntimeError):
    """The engine refused the page; the page is returned without text."""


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


def _tesseract(raster: Raster, timeout_s: float) -> tuple[OcrLine, ...] | None:
    try:
        return tesseract.recognise(raster, timeout_s)
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning(
            "OCR refused a %d x %d pixel page: %s", raster.width, raster.height, type(exc).__name__
        )
        return ()


def recognise(raster: Raster, timeout_s: float) -> tuple[OcrLine, ...] | None:
    """Lines in reading order, or None when recognition did not finish within timeout_s.

    On 2026-11-18 a process's first recognition took 30-35 s three times, and longer than
    120 s once, against 0.1-0.6 s a page otherwise, so a page gets its own deadline: the
    worker returns the pages read so far instead of being killed. On 2026-12-03 every
    recognition on the machine timed out for 36 minutes while the system's model compiler
    worked through a queue of requests, and other projects report first-request stalls with
    this API on macOS 27 (sw33tLie/macshot#439). What macOS does there is not established;
    30 fresh processes measured after the queue cleared each answered in under 0.5 s.
    Tesseract starts for each page and takes the same deadline.
    """
    if sys.platform == "linux":
        return _tesseract(raster, timeout_s)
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
    if isinstance(result, OcrFailed):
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
    """Finish a slow first recognition in a process of its own, so the next read is quick.

    A worker that runs out of time exits, and with it a recognition still loading; a later
    read would start over. A detached process recognises the sample line once and exits.
    """
    if sys.platform != "darwin":
        return  # Tesseract loads in well under a second.
    marker = paths().home / "run" / "ocr-warm-up"
    try:
        private_directory(marker.parent)
        if marker.exists() and time.time() - marker.stat().st_mtime < _WARM_GAP_S:
            return
        marker.touch(mode=0o600)
        subprocess.Popen(  # noqa: S603 - fixed interpreter and module
            [python_executable(), "-P", "-m", "hearth.engine.pdf.ocr", "300"],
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
    # Recognise the sample line: a warm-up after a timed-out read, and hearth doctor's check.
    sys.stdout.write(json.dumps(_check(float(sys.argv[1]))) + "\n")
