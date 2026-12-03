"""Each asked form's own section of the USCIS fee schedule (Form G-1055), and nothing else.

docs/DESIGN.md section 10, Publisher records named by the question. Asked for the fees of
two forms, a reply showed a bare table row naming the first form from the premium-processing
schedule (Form I-907's section, a fee for another request) and the second form's appendix
headings without rows; the first form's own fee was not in it, and a tester took the premium
fee for the filing fee (installed build, 2026-11-26). Here each form's own section is found
by its title line ("N-400 Application for Naturalization (uscis.gov/n-400)"): a table
row with its fee under the table's header, or the title with the fee lines around it, or, for a
form whose row says "Varies", its appendix's first rows with a count of the rest. A row of
another section that only mentions the form is never shown. A form whose own section cannot be
found is said to be missing, not filled from elsewhere.
"""

from __future__ import annotations

import re

_NUMBER = r"[A-Z]-\d{3}[A-Z]?"
_TITLE = re.compile(r"^(?:\|\s*)?(" + _NUMBER + r")\s+[A-Z][^|]*?\(uscis\.gov/[\w-]+\)")
_APPENDIX = re.compile(r"^\|\s*Appendix [A-Z]: (" + _NUMBER + r"),")
_NOISE = re.compile(
    r"^(?:<!-- page \d+ -->|Form G-1055 Edition .*|Form Number and Title Filing Category Fee\(s\))$"
)
_FEE = re.compile(r"\$\d|Filing:|^General filing", re.I)
_EDITION = re.compile(r"\bForm G-1055 Edition \d{1,2}/\d{1,2}/\d{2,4}\b")
_LEFT = "[… {} more lines of this form's section left out …]"


def _paragraphs(text: str) -> list[str]:
    return [p.strip() for p in text.split("\n\n") if p.strip()]


def _title(paragraph: str) -> str | None:
    match = _TITLE.match(paragraph)
    return match[1] if match else None


def _own_row(paragraph: str, form: str) -> tuple[str, str] | None:
    """The form's row in a table paragraph, with the table's header: (header, row)."""
    lines = paragraph.splitlines()
    for line in lines:
        if line.startswith("|") and _title(line) == form:
            header = "\n".join(lines[:2]) if len(lines) > 1 and "---" in lines[1] else ""
            return header, line
    return None


def _around(paragraphs: list[str], index: int) -> list[str]:
    """A title paragraph with its fee lines: the fee line just before it (the schedule's
    columns put it there) and what follows, up to the next form's title, less a fee line
    that belongs to that next form."""
    start = index - 1 if index and _FEE.search(paragraphs[index - 1]) else index
    end = next(
        (j for j in range(index + 1, len(paragraphs)) if _title(paragraphs[j])), len(paragraphs)
    )
    if end < len(paragraphs) and end - 1 > index and _FEE.search(paragraphs[end - 1]):
        end -= 1
    return [p for p in paragraphs[start:end] if not _NOISE.match(p)]


def _appendix(paragraphs: list[str], form: str) -> list[str] | None:
    start = next(
        (i for i, p in enumerate(paragraphs) if (m := _APPENDIX.match(p)) and m[1] == form), None
    )
    if start is None:
        return None
    end = next(
        (j for j in range(start + 1, len(paragraphs)) if _APPENDIX.match(paragraphs[j])),
        len(paragraphs),
    )
    return [p for p in paragraphs[start:end] if not _NOISE.match(p)]


def section(text: str, form: str) -> tuple[str, list[str]] | None:
    """The form's own section: a heading saying what it is, and its lines."""
    paragraphs = _paragraphs(text)
    for index, paragraph in enumerate(paragraphs):
        if (row := _own_row(paragraph, form)) and "| Varies |" not in row[1]:
            return f"**Form {form} · its row of the fee schedule**", [p for p in row if p]
        if not paragraph.startswith("|") and _title(paragraph) == form:
            return f"**Form {form} · its own section of the fee schedule**", _around(
                paragraphs, index
            )
    if lines := _appendix(paragraphs, form):
        return f"**Form {form} · its appendix of the fee schedule, fees by category**", lines
    return None


def _lines(parts: list[str]) -> list[str]:
    """A table's rows one by one, so a category-priced form shows its first rows."""
    lines: list[str] = []
    for part in parts:
        rows = part.splitlines()
        if part.startswith("|") and len(rows) > 1:
            lines.extend(row for row in rows if not re.fullmatch(r"\|(?:\s*:?-{3,}:?\s*\|)+", row))
        else:
            lines.append(part)
    return lines


def form_sections(text: str, size: int, forms: list[str]) -> str:
    """The schedule's edition, then each asked form's own section within its share of
    `size`, first lines first, with a count of the lines left out."""
    edition = _EDITION.search(text)
    head = ["USCIS fee schedule, Form G-1055", edition[0] if edition else "Edition not found"]
    blocks = ["\n\n".join(head)]
    share = max(300, (size - len(blocks[0])) // max(1, len(forms)))
    for form in forms:
        found = section(text, form)
        if found is None:
            blocks.append(
                f"**Form {form}**: its own section was not found in this schedule; "
                "no row is shown for it."
            )
            continue
        heading, parts = found
        lines = _lines(parts)
        kept: list[str] = []
        used = len(heading) + 2
        for line in lines:
            if used + len(line) + 2 > share - len(_LEFT) and kept:
                break
            kept.append(line)
            used += len(line) + 2
        rest = len(lines) - len(kept)
        blocks.append("\n\n".join([heading, *kept, *([_LEFT.format(rest)] if rest else [])]))
    return "\n\n".join(blocks)
