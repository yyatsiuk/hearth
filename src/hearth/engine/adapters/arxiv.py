"""arXiv papers as structured Markdown: metadata, abstract, full text with math, and citations.

The PDF loses math, section structure and figure captions. arXiv publishes most papers as
LaTeXML HTML (math as MathML with its TeX source), so an abstract or HTML link reads that,
and the PDF only when no HTML edition exists. A PDF link asked for the PDF and reads it.
OpenAlex adds who cites the paper (free, no key; Semantic Scholar's anonymous pool answered
429 to every request when this was built).
Sources: https://info.arxiv.org/help/api/user-manual.html,
https://info.arxiv.org/about/accessible_HTML.html, https://docs.openalex.org/.
"""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET  # element types only; parsing goes through defusedxml
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from defusedxml.ElementTree import fromstring

from hearth.engine.adapters.arxiv_subjects import SUBJECTS
from hearth.engine.adapters.common import document, html_markdown
from hearth.engine.direct import RawResource
from hearth.models import Document, ScrapeOptions

_HOSTS = frozenset({"arxiv.org", "www.arxiv.org", "export.arxiv.org"})
_PATH = re.compile(
    r"^/(?:abs|pdf|html)/((?:\d{4}\.\d{4,5}|[a-z-]+(?:\.[A-Z]{2})?/\d{7}))(v\d+)?(?:\.pdf)?/?$"
)
_ATOM = {"a": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}
_OPENALEX = "https://api.openalex.org/works"
_CITED_BY = 15
_PDF_WINDOW_WARNINGS = ("pdf_partial", "pdf_time_limit")
# LaTeXML repeats the title, authors and abstract that the metadata already gives.
_DUPLICATES = ("ltx_title_document", "ltx_authors", "ltx_abstract")
_TAG = re.compile(r"<(/?)(\w+)[^>]*?(/?)>")


@dataclass(frozen=True, slots=True)
class Paper:
    identifier: str
    version: str = ""
    pdf: bool = False

    @property
    def metadata_url(self) -> str:
        return f"https://export.arxiv.org/api/query?id_list={self.identifier}{self.version}"

    @property
    def html_url(self) -> str:
        return f"https://arxiv.org/html/{self.identifier}{self.version}"

    @property
    def pdf_url(self) -> str:
        return f"https://arxiv.org/pdf/{self.identifier}{self.version}"

    @property
    def text_url(self) -> str:
        return self.pdf_url if self.pdf else self.html_url

    @property
    def doi(self) -> str:
        # arXiv registers a DataCite DOI for every paper.
        return f"10.48550/arXiv.{self.identifier}"

    @property
    def work_url(self) -> str:
        return f"{_OPENALEX}/doi:{self.doi}?select=id,cited_by_count"


def citing_url(work_id: str) -> str:
    fields = "title,publication_year,cited_by_count,doi,id"
    query = f"filter=cites:{work_id}&sort=cited_by_count:desc&per-page={_CITED_BY}"
    return f"{_OPENALEX}?{query}&select={fields}"


def paper(url: str) -> Paper | None:
    parts = urlsplit(url)
    if (parts.hostname or "").lower() not in _HOSTS:
        return None
    match = _PATH.match(parts.path)
    if match is None:
        return None
    return Paper(match.group(1), match.group(2) or "", parts.path.startswith("/pdf/"))


def _text(entry: ET.Element, path: str) -> str:
    return " ".join((entry.findtext(path, default="", namespaces=_ATOM) or "").split())


def _subjects(entry: ET.Element) -> str:
    # The abstract page's Subjects line: primary category first (paper-arxiv-abs-attention).
    primary = entry.find("arxiv:primary_category", _ATOM)
    terms = [primary.get("term", "")] if primary is not None else []
    terms += [c.get("term", "") for c in entry.findall("a:category", _ATOM)]
    unique = [t for i, t in enumerate(terms) if t and t not in terms[:i]]
    return "; ".join(f"{SUBJECTS[t]} ({t})" if t in SUBJECTS else t for t in unique)


def _header(item: Paper, entry: ET.Element) -> tuple[str, list[str]]:
    title = _text(entry, "a:title") or f"arXiv:{item.identifier}"
    authors = [_text(author, "a:name") for author in entry.findall("a:author", _ATOM)]
    published, updated = _text(entry, "a:published")[:10], _text(entry, "a:updated")[:10]
    doi = _text(entry, "arxiv:doi")
    facts = [
        ", ".join(authors[:12]) + (" et al." if len(authors) > 12 else ""),
        f"arXiv:{item.identifier}{item.version}",
        published + (f" (updated {updated})" if updated and updated != published else ""),
    ]
    details = [
        ("Subjects", _subjects(entry)),
        ("Comments", _text(entry, "arxiv:comment")),
        ("Journal reference", _text(entry, "arxiv:journal_ref")),
    ]
    links = [
        f"[Abstract](https://arxiv.org/abs/{item.identifier}{item.version})",
        f"[PDF]({item.pdf_url})",
        f"[HTML]({item.html_url})",
        f"[arXiv DOI](https://doi.org/{item.doi})",
        *([f"[DOI](https://doi.org/{doi})"] if doi else []),
    ]
    lines = [f"# {title}", "", " · ".join(f for f in facts if f)]
    lines += [line for name, value in details if value for line in ("", f"{name}: {value}")]
    return title, [*lines, "", " · ".join(links)]


def _abstract(entry: ET.Element) -> list[str]:
    summary = _text(entry, "a:summary")
    return ["", "## Abstract", "", summary] if summary else []


def _block(html: str, class_name: str, start: int = 0) -> tuple[int, int] | None:
    """Span of the first element at or after `start` carrying `class_name`, with its children."""
    pattern = rf'<(\w+)[^>]*\bclass="[^"]*\b{re.escape(class_name)}\b[^"]*"[^>]*>'
    opening = re.compile(pattern).search(html, start)
    if opening is None:
        return None
    name, depth = opening.group(1), 0
    for tag in _TAG.finditer(html, opening.start()):
        if tag.group(2) != name or tag.group(3):
            continue
        depth += -1 if tag.group(1) else 1
        if depth == 0:
            return opening.start(), tag.end()
    return None


def _without_block(html: str, class_name: str) -> str:
    span = _block(html, class_name)
    return html if span is None else html[: span[0]] + html[span[1] :]


def _without_all(html: str, class_name: str) -> str:
    while (span := _block(html, class_name)) is not None:
        html = html[: span[0]] + html[span[1] :]
    return html


def _author_notes(html: str, base: str) -> list[str]:
    """Notes on the author block ("Equal contribution."), which the PDF prints as footnotes.

    Names come from the metadata; affiliations and e-mail addresses stay out. Footnote marks
    and LaTeXML's "thanks:" labels are removed, so a note that only points at another is empty.
    """
    authors = _block(html, "ltx_authors")
    if authors is None:
        return []
    block, notes, position = html[authors[0] : authors[1]], list[str](), 0
    while (span := _block(block, "ltx_note_content", position)) is not None:
        content = block[span[0] : span[1]]
        for noise in ("ltx_note_mark", "ltx_note_type", "ltx_tag"):
            content = _without_all(content, noise)
        note = " ".join(html_markdown(content, base).split())
        if note and note not in notes:
            notes.append(note)
        position = span[1]
    return ["", "## Author notes", "", *(f"- {note}" for note in notes)] if notes else []


def _full_text(html: str, base: str) -> str:
    start = html.find("<article")
    end = html.rfind("</article>")
    article = html[start : end + len("</article>")] if start >= 0 < end else html
    for class_name in _DUPLICATES:
        article = _without_block(article, class_name)
    # Figures are relative to the paper's folder (https://arxiv.org/html/<id>/x1.png).
    return html_markdown(article, base.rstrip("/") + "/")


def _cited_by(work: dict[str, Any] | None, citing: dict[str, Any] | None) -> list[str]:
    if work is None:
        return []
    lines = ["", f"## Cited by ({work.get('cited_by_count') or 0} works, per OpenAlex)"]
    rows: list[dict[str, Any]] = [r for r in (citing or {}).get("results") or [] if r.get("title")]
    if rows:
        # Readers who grep a saved paper land on one line; each line names its direction.
        note = "Later works that cite this paper, most cited first. This is not this paper's"
        lines += ["", f"{note} reference list; that is in the full text below.", ""]
    for row in rows:
        link = row.get("doi") or row.get("id") or ""
        title = f"[{row['title']}]({link})" if link else row["title"]
        year, cited = row.get("publication_year") or "n.d.", row.get("cited_by_count") or 0
        lines.append(f"- Cited by: {title} ({year}, {cited} citations)")
    return lines


def _citations(resources: Sequence[RawResource]) -> list[str]:
    # Stored URLs are re-encoded when key parameters are stripped; match on the path.
    work = next((r for r in resources if "/works/doi:" in urlsplit(r.url).path), None)
    citing = next(
        (r for r in resources if urlsplit(r.url).path == "/works" and "cites" in r.url), None
    )
    return _cited_by(
        json.loads(work.body) if work else None, json.loads(citing.body) if citing else None
    )


def parse(url: str, resources: Sequence[RawResource], options: ScrapeOptions) -> Document:
    item = paper(url)
    assert item is not None
    by_url = {resource.url: resource for resource in resources}
    feed = fromstring(by_url[item.metadata_url].body)
    entry = feed.find("a:entry", _ATOM)
    if entry is None or not _text(entry, "a:title"):
        raise ValueError(f"arXiv has no paper {item.identifier}")
    title, lines = _header(item, entry)
    # A PDF link reads the PDF even when an HTML edition exists (pdf-arxiv-attention).
    html = None if item.pdf else by_url.get(item.html_url)
    text = html.body.decode("utf-8", "replace") if html else ""
    lines += _author_notes(text, item.html_url + "/") + _abstract(entry)
    # Citations go right after the abstract: a paper's full text is longer than one page of
    # tool output, and an agent should see the paper's impact without paging to the end.
    lines += _citations(resources)
    warnings: tuple[str, ...] = ()
    meta: dict[str, str] = {}
    if html:
        lines += ["", _full_text(text, item.html_url)]
    elif pdf := by_url.get(item.pdf_url):
        from hearth.engine.pdf import read_pdf  # noqa: PLC0415 - only for PDF reads

        read = read_pdf(pdf, first_page=options.first_page)
        lines += ["", read.markdown]
        warnings = () if item.pdf else ("arxiv_pdf_only",)
        # A long PDF is read a window of pages at a time; the reader must still be told.
        warnings += tuple(w for w in read.diagnostics.warnings if w in _PDF_WINDOW_WARNINGS)
        meta = read.meta
    result = document(url, title, "\n".join(lines), options, warnings, base_url=item.html_url + "/")
    return result.model_copy(update={"meta": meta}) if meta else result
