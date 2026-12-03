"""Read a publisher record's summary and full text as views of one cached document."""

from dataclasses import dataclass

from hearth.models import Document
from hearth.output.paging import _slice
from hearth.output.sections import sections
from hearth.tools.caller import available, command, scrape_step, words

SUMMARY_CHARS = "record_summary_chars"
# A record that changes within the day names how long a cached reading may answer for it.
RECORD_TTL = "record_ttl_s"

_IDENTIFIER_LABELS = {
    "docket": "Docket identifiers",
    "docket id": "Docket identifiers",
    "docket ids": "Docket identifiers",
    "docket identifier": "Docket identifiers",
    "docket identifiers": "Docket identifiers",
    "docket number": "Docket identifiers",
    "regulation id numbers": "RIN",
    "regulation identifier number": "RIN",
    "rin": "RIN",
    "cfr references": "CFR references",
}


@dataclass(frozen=True, slots=True)
class RecordView:
    summary: str
    body: str
    start: int

    @property
    def citation(self) -> str:
        # The title and the two lines identifying the publication open every record.
        return "\n\n".join(self.summary.split("\n\n", 3)[:3])

    @property
    def reference(self) -> str:
        if not self.body:
            for paragraph in self.summary.split("\n\n"):
                if paragraph.startswith("[Official published PDF]("):
                    return self.citation + "\n\n" + paragraph
        return self.citation

    def identifier(self, query: str) -> str:
        key = " ".join(query.casefold().strip(" ?`").replace("_", " ").split())
        label = _IDENTIFIER_LABELS.get(key)
        if label is None:
            return ""
        for paragraph in self.summary.split("\n\n")[3:5]:
            for field in paragraph.split(" · "):
                if field.startswith(label + ": "):
                    return field
        return ""

    def navigation(self, limit: int) -> str:
        summary, _ = _slice(self.summary, limit, 0)
        prefix = f"Full text: {len(self.body.split()):,} words. "
        original = (
            f"Read with section or query, start at offset={self.start}, "
            "or save the whole document with save_to."
        )
        help_line = words(
            original, f"Use --section, --query or --offset {self.start}. Save with -o FILE."
        )
        if command() != "scrape":
            help_line = (
                "Read with " + scrape_step(f"offset={self.start}", f"--offset {self.start}") + "."
            )
        start = f"{summary}\n\n{prefix}{help_line}"
        # Changing the instruction must not change which headings fit.
        room = limit - len(start) - len(original) + len(help_line)
        if room < 0:
            return summary
        headings = sections(self.body)
        if not headings:
            return start
        # Show the top two levels; use the same section numbers as the whole document
        # (the record's title precedes the body). Long outlines have their own tool.
        level = min(heading.level for heading in headings)
        rows = [
            f"{heading.number + 1}. {heading.title[:150]}"
            for heading in headings
            if heading.level <= level + 1
        ][:12]
        original_note = "\nSee all headings with outline."
        note = (
            words(original_note, "\nHeadings: hearth outline URL.") if available("outline") else ""
        )
        result = start
        for row in rows:
            if len(row) + 1 > room - len(original_note):
                return result + note if len(original_note) <= room else result
            result += "\n" + row
            room -= len(row) + 1
        return result + note if len(rows) < len(headings) else result


def record_view(doc: Document) -> RecordView | None:
    raw = doc.meta.get(SUMMARY_CHARS, "")
    if not (0 < len(raw) < 8 and raw.isascii() and raw.isdecimal()):
        return None
    end = int(raw)
    if not 0 < end <= len(doc.markdown):
        return None
    start = end + 2  # the blank line between the record and the document body
    return RecordView(doc.markdown[:end], doc.markdown[start:], start)
