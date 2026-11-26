"""Read a publisher record's summary and full text as views of one cached document."""

from dataclasses import dataclass

from hearth.models import Document
from hearth.paging import _slice
from hearth.sections import sections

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
        help_line = (
            f"Full text: {len(self.body.split()):,} words. Read with section or query, "
            f"start at offset={self.start}, or save the whole document with save_to."
        )
        start = f"{summary}\n\n{help_line}"
        if len(start) > limit:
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
        note = "\nSee all headings with outline."
        result = start
        for row in rows:
            if len(result) + len(row) + 1 > limit - len(note):
                return result + note if len(result) + len(note) <= limit else result
            result += "\n" + row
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
