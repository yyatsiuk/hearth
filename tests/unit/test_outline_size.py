"""A long outline shows its upper levels; one section's subsections are listed on request."""

from hearth.output.render import render_outline_document
from tests.support.fake_engine import page


def _doc():
    parts = ["# Spec\n\nIntro.\n"]
    for chapter in range(1, 21):
        parts.append(f"## {chapter}. Chapter {chapter}\n\nText.\n")
        parts += [f"### {chapter}.{part}. Part {part}\n\nBody.\n" for part in range(1, 15)]
    return page("https://example.org/spec", text="\n".join(parts))


def test_a_300_section_outline_shows_upper_levels_and_counts_the_rest() -> None:
    text = render_outline_document(_doc())
    assert "Outline: 301 sections" in text
    assert "## 3. Chapter 3" in text and "### 3.1. Part 1" not in text
    assert "(+14 subsections)" in text
    assert "Showing 21 of 301 sections" in text and 'section="<number or title>"' in text
    assert len(text.splitlines()) < 40


def test_outline_of_one_section_lists_its_subsections_with_document_numbers() -> None:
    text = render_outline_document(_doc(), "3. Chapter 3")
    assert "### 3.1. Part 1" in text and "### 3.14. Part 14" in text
    assert "## 4. Chapter 4" not in text and "### 2.1. Part 1" not in text
    # Chapter 3 is the 32nd heading of the page; its first part is the 33rd.
    assert "32  " in text and "33  " in text
    assert "No section matches" in render_outline_document(_doc(), "99. Nope")


def test_a_short_outline_is_unchanged() -> None:
    doc = page("https://example.org/a", text="# A\n\n## B\n\nx\n\n### C\n\ny\n")
    text = render_outline_document(doc)
    assert "### C" in text and "Showing" not in text and "subsections)" not in text
