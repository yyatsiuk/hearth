from datetime import UTC, datetime
from pathlib import Path

import pytest

from hearth.cache.store import SQLiteCache
from hearth.engine.direct.client import RawResource
from hearth.engine.direct.resources import from_raw
from hearth.engine.document.assemble import from_snapshot, stats
from hearth.engine.snapshot.page import PageSnapshot
from hearth.models import ScrapeOptions
from tests.support.pdf_builder import PdfBuilder
from tests.unit.engine.test_extraction import n

URL = "https://example.com/article"


@pytest.mark.parametrize(
    "text,units", [("中文内容" * 128, 512), ("かなカナ" * 13, 52), ("한국어글" * 13, 52)]
)
async def test_cjk_article_has_content_units_and_is_cached(
    text: str, units: int, tmp_path: Path
) -> None:
    snapshot = PageSnapshot(URL, URL, n("body", "", n("article", "", n("p", text))))
    document = from_snapshot(snapshot, ScrapeOptions())
    assert document.ok
    assert document.stats.words == units
    assert "thin_content" not in document.diagnostics.warnings
    cache = SQLiteCache(tmp_path / "cache.db")
    await cache.put(URL, ScrapeOptions(), document)
    assert await cache.get(URL, ScrapeOptions()) is not None


@pytest.mark.parametrize("character,count", [("中", 49), ("中", 50), ("カ", 49), ("한", 49)])
def test_cjk_thin_content_threshold(character: str, count: int) -> None:
    document = from_snapshot(PageSnapshot(URL, URL, n("p", character * count)), ScrapeOptions())
    assert document.stats.words == count
    assert ("thin_content" in document.diagnostics.warnings) is (count < 50)


@pytest.mark.parametrize(
    "text,units",
    [
        ("", 0),
        ("hello world", 2),
        ("English中文かな한글words", 8),
        ("中文\uff0c内容。", 4),
        ("かな・カナ", 4),
        ("𠀀カ한", 3),
    ],
)
def test_stats_count_cjk_units_alongside_words(text: str, units: int) -> None:
    assert stats(text).words == units
    assert stats(text).chars == len(text)


def test_cjk_pdf_uses_same_content_units() -> None:
    pdf = PdfBuilder().page()
    # Every row differs: where the font is not installed (CI's Linux), PDFium gives glyphs
    # empty boxes and drops a row that repeats the one above as a duplicate drawing.
    rows = ("中文内容", "分布式锁", "数据系统", "网络协议")
    rows += ("操作系统", "编译原理", "机器学习", "信息检索")
    for row, word in enumerate(rows):
        pdf.text(72, 72 + row * 20, word * 16, size=7, font="china-s")
    raw = RawResource(
        URL, URL, 200, {"content-type": "application/pdf"}, pdf.build(), datetime.now(UTC)
    )
    document = from_raw(raw)
    assert document is not None and document.ok
    assert document.stats.words == 512
    assert "thin_content" not in document.diagnostics.warnings
