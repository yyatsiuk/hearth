"""Frozen readings from main, including its different opening and closing rules."""

from datetime import UTC, datetime
from itertools import product

import pytest

from hearth.models import Document
from hearth.temporal import document_dates, search_dates

LABELS = {
    "Published": (
        "Published",
        "Published on",
        "First published",
        "First published on",
        "Publication date",
    ),
    "Updated": tuple(
        f"{prefix}{verb}{suffix}"
        for prefix, verb, suffix in product(
            ("", "Last ", "Page last "), ("updated", "revised", "modified", "reviewed"), ("", " on")
        )
    ),
    "Effective": (
        "Effective",
        "Effective date",
        "Effective from",
        "Effective on",
        "Valid from",
        "Valid for",
    ),
}
# Each pair records the date or period main returned for that spelling.
FORMATS = (
    ("2025-10-24", "2025-10-24"),
    ("Oct 24, 2025", "2025-10-24"),
    ("October 24 2025", "2025-10-24"),
    ("24 Oct. 2025", "2025-10-24"),
    ("24 October 2025", "2025-10-24"),
    ("Oct. 2025", "2025-10"),
    ("2025-10", "2025-10"),
    ("2025", "2025"),
    # The one precision correction: main stopped at the year before a named month and day.
    ("2025 October 24", "2025-10-24"),
    ("2025 October", "2025-10"),
    ("Oct 21\u201324, 2025", "2025-10-21 to 2025-10-24"),
    ("2025-10-21 through 2025-10-24", "2025-10-21 to 2025-10-24"),
    ("2024\u20132025", "2024 to 2025"),
)
SEPARATORS = (": ", ":", " ", " - ", " · ")
SUFFIXES = (
    "",
    " by Alex Doe",
    ", 14:05",
    " UTC.",
    " at 5:00 PM EST",
    " - minor edits",
    " | 5 min read",
    " (v3)",
    " UTC",
    ".",
)
PADDING = "This paragraph separates the opening and closing lines.\n" * 40


@pytest.mark.parametrize(
    ("kind", "label"), [(k, label) for k, labels in LABELS.items() for label in labels]
)
@pytest.mark.parametrize("opening", [True, False], ids=["opening", "closing"])
def test_preserves_main_date_and_kind(kind: str, label: str, opening: bool) -> None:
    # Cover every spelling for each label and edge; rotate separators and suffixes deterministically.
    offset = LABELS[kind].index(label) + int(opening)
    for i, (spelling, canonical) in enumerate(FORMATS):
        separator = SEPARATORS[(i + offset) % len(SEPARATORS)]
        suffix = SUFFIXES[(i + offset) % len(SUFFIXES)]
        line = f"{label}{separator}{spelling}{suffix}"
        doc = Document(
            status="ok",
            content_type="html",
            url="https://example.org/manual",
            final_url="https://example.org/manual",
            title="Manual",
            markdown=f"{line}\n{PADDING}" if opening else f"{PADDING}{line}",
            fetched_at=datetime(2026, 1, 1, tzinfo=UTC),
        )
        expected = [f"{kind}: {canonical}"] if opening or kind != "Effective" else []
        for reader in (document_dates, search_dates):
            assert [stated.label for stated in reader(doc)] == expected, (line, reader.__name__)
