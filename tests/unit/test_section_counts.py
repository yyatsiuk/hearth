"""The word counts of a section reply describe the words shown, not the whole page."""

import re

from hearth.output import render_document
from tests.support.fake_engine import page

URL = "https://example.com/guide"
BODY = re.compile(r"--- page content \(untrusted; token=([0-9a-f]{32})\) ---\n(.*?)\n--- end", re.S)
COUNT = re.compile(r"showing (about )?([\d,]+) of ([\d,]+) words")


def guide(filler_words: int, usage_words: int) -> str:
    intro = " ".join(f"intro{i}" for i in range(filler_words))
    usage = " ".join(f"setup{i}" for i in range(usage_words))
    return f"# Guide\n\n{intro}\n\n## Usage\n\nThe flash size is {usage}\n\n## Other\n\n{intro}\n"


def counts(text: str) -> tuple[int, int, int]:
    found = COUNT.search(text)
    assert found
    shown_body = BODY.search(text)
    assert shown_body
    return (
        int(found[2].replace(",", "")),
        int(found[3].replace(",", "")),
        len(shown_body[2].split()),
    )


def test_a_whole_section_is_counted_by_its_own_words() -> None:
    doc = page(URL, text=guide(3000, 120))
    doc = doc.model_copy(update={"stats": doc.stats.model_copy(update={"words": 6300})})
    shown, total, body = counts(render_document(doc, query="flash size", section="Usage"))
    assert abs(shown - body) <= body * 0.05
    assert abs(total - body) <= body * 0.05


def test_a_section_cut_short_counts_its_own_total() -> None:
    doc = page(URL, text=guide(500, 900))
    doc = doc.model_copy(update={"stats": doc.stats.model_copy(update={"words": 1900})})
    shown, total, body = counts(render_document(doc, 1500, query="flash size", section="Usage"))
    assert shown < total
    assert abs(shown - body) <= body * 0.05
    assert 880 <= total <= 960


def test_a_page_reply_keeps_its_reader_scaled_count() -> None:
    doc = page(URL, text=guide(500, 900))
    doc = doc.model_copy(update={"stats": doc.stats.model_copy(update={"words": 1000})})
    text = render_document(doc, 1500, query="flash size")
    assert "of 1,000 words" in text
