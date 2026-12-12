"""T1 names a document instead of its URL. The name is unique inside the frame."""

import re
from dataclasses import dataclass
from pathlib import Path

from evals.capability.network import Reject
from evals.capability.pools_index import Candidate
from pypdf import PdfReader

# The candidate kind each T1 frame yields, and the very hard row whose dial it keeps.
# A NIST candidate is the publication's record page; the draw resolves it to the PDF.
_KIND = {
    "pdf": "B2",
    "nist-detail": "B2",
    "csv": "B3",
    "xlsx": "B3",
    "page": "B4",
    "video": "B7",
}


@dataclass(frozen=True)
class DocumentName:
    title: str
    publisher: str
    year: str

    @property
    def label(self) -> str:
        return f"{self.title} ({self.publisher}, {self.year})"

    @property
    def query(self) -> str:
        return f'"{self.title}" {self.publisher} {self.year}'


@dataclass(frozen=True)
class SearchHit:
    title: str
    url: str


def dial_for(kind: str) -> str:
    try:
        return _KIND[kind]
    except KeyError:
        raise Reject(f"no find-then-read dial for {kind}") from None


def document_name(evidence: dict[str, object], candidate: Candidate) -> DocumentName:
    """Title, publisher and a four-digit year. A missing part rejects the candidate."""
    # A reader's own name (a page or video title) comes first, then the index record, then a
    # PDF's metadata, which is often a word processor's file name.
    raw = _text(
        evidence.get("document_title")
        or evidence.get("title")
        or candidate.title
        or evidence.get("pdf_title")
    )
    wiki = raw.endswith(" - Wikipedia")
    title = raw[: -len(" - Wikipedia")].strip() if wiki else raw
    publisher = _text(
        evidence.get("publisher") or candidate.publisher or evidence.get("pdf_publisher")
    )
    if wiki:
        publisher = publisher or "Wikipedia"
    year = _year(
        evidence.get("year") or candidate.year or evidence.get("pdf_year") or _year_in(title)
    )
    if not title or not publisher or not year:
        raise Reject("document name incomplete")
    return DocumentName(title, publisher, year)


def bind_name(evidence: dict[str, object], candidate: Candidate) -> dict[str, object]:
    name = document_name(evidence, candidate)
    return evidence | {
        "document_title": name.title,
        "publisher": name.publisher,
        "year": name.year,
        "document_label": name.label,
        "name_query": name.query,
    }


def t1_question(question: str, url: str, label: str) -> str:
    """The public prompt. Empty when a URL would remain in it."""
    text = question.replace(url, label)
    text = re.sub(r"^Read https?://\S+\s*", "", text).strip()
    if re.search(r"https?://", text):
        return ""
    if label not in text:
        body = text[0].lower() + text[1:] if text else ""
        text = f"In {label}, {body}".rstrip(", ")
    return text


def name_is_unique(name: DocumentName, frame: list[DocumentName]) -> bool:
    """True when no other document in the frame carries this title, publisher and year.

    The frame is the qualified pool and the index records the candidate came from.
    A search engine is not part of the check.
    """
    own = _key(name)
    return all(_key(other) != own for other in frame)


def index_name(evidence: dict[str, object], meta: dict[str, str]) -> dict[str, object]:
    """Index records supply the name. PDF metadata fills only a part they omit.

    PDF evidence has no name of its own, so the metadata is kept under its own keys: stored as
    the title it outranked the index record in document_name (benchmark 3 pilot, 2026-12-11).
    """
    return evidence | {
        f"pdf_{key}": meta.get(key, "").strip() for key in ("title", "publisher", "year")
    }


def _key(name: DocumentName) -> tuple[str, str, str]:
    return (name.title.casefold(), name.publisher.casefold(), name.year)


def pdf_identity(path: Path) -> dict[str, str]:
    """Title, publisher and year from a PDF's own metadata. No page is rendered."""
    info = PdfReader(str(path)).metadata
    if info is None:
        return {"title": "", "publisher": "", "year": ""}
    created = info.creation_date
    return {
        "title": info.title or "",
        "publisher": info.author or "",
        "year": str(created.year) if created else "",
    }


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _year(value: object) -> str:
    text = _text(value)
    return text[:4] if len(text) >= 4 and text[:4].isdigit() else ""


def _year_in(title: str) -> str:
    found = re.search(r"\b(1[89]\d{2}|20\d{2})\b", title)
    return found[1] if found else ""
