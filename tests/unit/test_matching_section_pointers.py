"""An omitted section has a working selector in the original document."""

import re

from hearth.answers.passages.select import select
from hearth.output.document import render_document
from hearth.output.sections import find, sections
from tests.support.fake_engine import page


def test_named_match_counts_distinct_sections_and_uses_global_selectors_in_a_scoped_read() -> None:
    markdown = (
        "# Shop\n\nGeneral rules.\n\n## Notes\n\nTools are stored here.\n\n"
        "# Plant\n\n## Needle bearings\n\nRepack with white grease."
    )
    for n in range(6):
        markdown += f"\n\n## Notes\n\nInspect the needle bearings at station {n}."
    for n in range(30):
        markdown += f"\n\n## Valve {n}\n\nTighten the screws on this housing."
    markdown += "\n\n## Sewing\n\nThread the needle.\n\n## Compass\n\nTake bearings."
    doc = page("https://example.org/handbook", text=markdown)
    reply = render_document(doc, 350, query="Needle bearings", section="Plant")
    line = next(s for s in reply.splitlines() if "more matching sections" in s)
    assert line.startswith("6 more matching sections")
    selectors = re.findall(r'section="(\d+)"', line)
    assert len(selectors) == 4 and "Repack with white grease" in reply
    for n, selector in enumerate(selectors):
        match = find(sections(markdown), selector)
        assert match and f"at station {n}." in markdown[match.start : match.end]


def test_reprinted_source_and_partially_visible_sections_are_not_new_matches() -> None:
    first = "## Bench\n\nInspect the needle bearings on the test bench before turning the crank."
    second = "## Storage\n\nNeedle bearings require a dry cabinet. "
    repeat = "Use the numbered tray and mark the housing before installation. "
    copied = f"{first}\n\n{repeat * 3}\n\n{second}{repeat * 4}"
    spare = "".join(f"\n\n## Clamp {n}\n\nAdjust the handle." for n in range(25))
    source = f"# Manual\n\n## Needle bearings\n\nUse light oil.\n\n{copied}\n\n{copied}{spare}"
    excerpt = select(source, "Needle bearings", 350)
    assert "Use light oil" in excerpt.text and excerpt.more_sections == 2
    outline = sections(source)
    for selector in excerpt.more:
        match = find(outline, selector)
        assert match and match.title in {"Bench", "Storage"}


def test_numbers_after_a_product_facts_lead_refer_to_the_original_page() -> None:
    markdown = (
        "# Catalogue\n\n**Product** Bearing pack\n- **Price** $18\n\n"
        "*Product facts from structured data.*\n\n"
        "# Maintenance\n\n## Needle bearings\n\nUse light oil."
    )
    for n in range(3):
        markdown += f"\n\n## Instructions\n\nInspect the needle bearings at position {n}."
    markdown += "".join(f"\n\n## Blank {n}\n\nStore clamp {n}." for n in range(30))
    doc = page("https://example.org/product", text=markdown)
    reply = render_document(doc, 700, query="Needle bearings")
    pointers = next(line for line in reply.splitlines() if "more matching sections" in line)
    assert "Bearing pack" in reply and "3 more matching sections" in pointers
    for n, selector in enumerate(re.findall(r'section="(\d+)"', pointers)):
        match = find(sections(markdown), selector)
        assert match and f"at position {n}." in markdown[match.start : match.end]
