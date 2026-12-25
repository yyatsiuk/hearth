"""Tesseract's table of words becomes lines with boxes in page points, and its failures are told."""

import sys
from pathlib import Path

import pytest

from hearth.engine.pdf import ocr, tesseract
from hearth.engine.pdf.source import Raster
from tests.support.platform import posix_shell

# Two lines of one paragraph as Tesseract 5.5 prints them, at 200 dpi.
TABLE = """level\tpage_num\tand ten more names
1\t1\t0\t0\t0\t0\t0\t0\t1700\t2200\t-1\t
4\t1\t1\t1\t1\t0\t200\t100\t500\t30\t-1\t
5\t1\t1\t1\t1\t1\t200\t100\t100\t30\t96\tHe
5\t1\t1\t1\t1\t2\t320\t104\t180\t26\t90\tsaid "no
5\t1\t1\t1\t2\t1\t200\t150\t140\t30\t80\tmore"
5\t1\t1\t1\t2\t2\t360\t150\t20\t30\t12\t 
"""


def test_words_become_lines_in_page_points() -> None:
    first, second = tesseract.parse(TABLE, scale=2.0)
    assert (first.text, second.text) == ('He said "no', 'more"')
    assert first.bbox == (100.0, 50.0, 250.0, 65.0) and second.bbox == (100.0, 75.0, 170.0, 90.0)
    assert first.confidence == pytest.approx(0.93)


def _program(folder: Path, monkeypatch: pytest.MonkeyPatch, body: str) -> None:
    program = folder / "tesseract"
    program.write_text(
        '#!/bin/sh\n[ "$1" = --list-langs ] && printf "List (3):\\ndeu\\neng\\nosd\\n" && exit\n'
        + body,
        encoding="utf-8",
    )
    program.chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}:/usr/bin:/bin")
    monkeypatch.setattr(sys, "platform", "linux")
    tesseract.languages.cache_clear()
    ocr.unavailable.cache_clear()


@pytest.fixture(autouse=True)
def forget_the_stand_in():
    yield
    tesseract.languages.cache_clear()
    ocr.unavailable.cache_clear()


# 3 x 2 pixels in rows of 4 bytes: the fourth byte of a row is padding.
PAGE = Raster(pixels=b"abc.def.", width=3, height=2, stride=4, scale=200 / 72)


@posix_shell
def test_the_page_is_sent_as_an_image_with_every_installed_language(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    table = tmp_path / "table"
    table.write_text(TABLE, encoding="utf-8")
    body = f'echo "$@" > {tmp_path}/arguments; cat > {tmp_path}/image; cat {table}\n'
    _program(tmp_path, monkeypatch, body)
    assert ocr.unavailable() is None
    lines = ocr.recognise(PAGE, 10)
    assert lines is not None and len(lines) == 2
    assert (tmp_path / "image").read_bytes() == b"P5 3 2 255\nabcdef"
    arguments = (tmp_path / "arguments").read_text(encoding="utf-8")
    assert "--dpi 200" in arguments and "-l eng+deu" in arguments


@posix_shell
def test_a_page_out_of_time_or_refused_does_not_fail_the_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _program(tmp_path, monkeypatch, "exec sleep 20\n")
    assert ocr.recognise(PAGE, 0.3) is None
    assert ocr.recognise(PAGE, 0) is None
    _program(tmp_path, monkeypatch, "exit 1\n")
    assert ocr.recognise(PAGE, 10) == ()
    with pytest.raises(ocr.OcrFailed):
        ocr.recognise(PAGE, 10, strict=True)


def test_linux_without_tesseract_names_the_package(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(tesseract, "program", lambda: None)
    ocr.unavailable.cache_clear()
    assert "apt install tesseract-ocr" in str(ocr.unavailable())
