"""A second process asking while macOS compiles the model has it compiled a second time."""

import subprocess
import sys
import threading
import time
from collections.abc import Iterator

import pytest

from hearth.config import paths
from hearth.engine.pdf import ocr as pdf_ocr
from hearth.engine.pdf.ocr_layout import OcrLine
from hearth.system.locks import try_lock

LINE = (OcrLine("read", (0, 0, 1, 1), 1.0),)


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[float]]:
    calls: list[float] = []
    monkeypatch.setattr(pdf_ocr.sys, "platform", "darwin")
    monkeypatch.setattr(pdf_ocr, "_vision", lambda _: calls.append(time.monotonic()) or LINE)
    yield calls


def _lock_file():
    path = paths().home / "run" / "ocr-warm-up.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path.open("a", encoding="utf-8")


def _recognise(timeout_s: float):
    return pdf_ocr.recognise(None, timeout_s)  # type: ignore[arg-type] - _vision is faked


def test_recognition_waits_for_a_running_warm_up(asked) -> None:
    held = _lock_file()
    assert try_lock(held)
    released: list[float] = []
    timer = threading.Timer(0.3, lambda: (released.append(time.monotonic()), held.close()))
    timer.start()
    assert _recognise(10) == LINE
    timer.join()
    assert len(asked) == 1 and asked[0] >= released[0]


def test_a_warm_up_that_outlasts_the_time_limit_gets_no_second_build(asked) -> None:
    with _lock_file() as held:
        assert try_lock(held)
        started = time.monotonic()
        assert _recognise(0.3) is None
        assert 0.3 <= time.monotonic() - started < 2
    assert asked == []


def test_a_warm_up_that_dies_blocks_nobody(asked) -> None:
    _lock_file().close()
    path = paths().home / "run" / "ocr-warm-up.lock"
    code = (
        "import sys, time; from hearth.system.locks import try_lock; "
        "f = open(sys.argv[1], 'a', encoding='utf-8'); assert try_lock(f); "
        "print('held', flush=True); time.sleep(60)"
    )
    command = [sys.executable, "-c", code, str(path)]
    with subprocess.Popen(command, stdout=subprocess.PIPE, encoding="utf-8") as holder:
        assert holder.stdout is not None and holder.stdout.readline().strip() == "held"
        holder.kill()
        holder.wait()
        assert _recognise(5) == LINE


def test_a_warm_up_leaves_it_to_a_recognition_already_running(asked, monkeypatch) -> None:
    checked: list[float] = []
    monkeypatch.setattr(pdf_ocr.os, "nice", lambda _: None, raising=False)

    def while_recognising(_):
        monkeypatch.setattr(pdf_ocr, "recognise_now", lambda *_: checked.append(1) or ())
        pdf_ocr.run_warm_up(1)
        return LINE

    monkeypatch.setattr(pdf_ocr, "_vision", while_recognising)
    assert _recognise(5) == LINE
    assert checked == []


def test_a_recognition_out_of_time_lets_the_next_warm_up_start(asked, monkeypatch) -> None:
    done = threading.Event()
    monkeypatch.setattr(pdf_ocr, "_vision", lambda _: done.wait(5) and LINE)
    assert _recognise(0.1) is None
    with _lock_file() as held:
        assert try_lock(held)
    done.set()


def test_two_recognitions_do_not_wait_for_each_other(asked) -> None:
    with _lock_file() as held:
        assert try_lock(held, shared=True)
        assert _recognise(1) == LINE


def test_linux_waits_for_no_warm_up(monkeypatch) -> None:
    monkeypatch.setattr(pdf_ocr.sys, "platform", "linux")
    monkeypatch.setattr(pdf_ocr, "_tesseract", lambda *_: LINE)
    with _lock_file() as held:
        assert try_lock(held)
        assert _recognise(5) == LINE
