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
import logging
import re
import xml.etree.ElementTree as ET  # element types only; parsing goes through defusedxml
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode, urlsplit

from defusedxml.ElementTree import fromstring

from hearth.engine.adapters.arxiv_subjects import SUBJECTS
from hearth.engine.adapters.common import document
from hearth.engine.adapters.preprint_publication import doi_name, indexed_publication
from hearth.engine.direct.client import RawResource
from hearth.engine.html import html_markdown
from hearth.models import Document, ScrapeOptions

log = logging.getLogger(__name__)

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
        return "https://export.arxiv.org/api/query?" + urlencode(
            {"id_list": self.identifier + self.version}
        )

    @property
    def record_url(self) -> str:
        """The record of this version and of the newest one in one answer.

        arXiv returns one entry when they are the same, and only the newest when this version
        does not exist (checked 2026-12-24).
        """
        if not self.version:
            return self.metadata_url
        return "https://export.arxiv.org/api/query?" + urlencode(
            {"id_list": f"{self.identifier}{self.version},{self.identifier}"}
        )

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
        return f"{_OPENALEX}/doi:{self.doi}?select=id,cited_by_count,doi,locations,biblio"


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


def _records(raw: RawResource, item: Paper) -> tuple[ET.Element, ET.Element]:
    """The version read and the newest one, from an answer to `record_url`."""
    root: ET.Element = fromstring(raw.body)
    entries = root.findall("a:entry", _ATOM)
    pinned = next((e for e in entries if _version(e) == item.version), None)
    entry = _checked(entries[0] if pinned is None and entries else pinned, item)
    same = [
        e for e in entries if (p := paper(_text(e, "a:id"))) and p.identifier == item.identifier
    ]
    return entry, max(same, key=lambda e: int(_version(e)[1:] or 0), default=entry)


def _entry(raw: RawResource, item: Paper) -> ET.Element:
    root: ET.Element = fromstring(raw.body)
    return _checked(root.find("a:entry", _ATOM), item)


def _checked(entry: ET.Element | None, item: Paper) -> ET.Element:
    if entry is None or not _text(entry, "a:title"):
        raise ValueError(f"arXiv has no paper {item.identifier}")
    if identifier := _text(entry, "a:id"):
        actual = paper(identifier)
        if (
            not actual
            or actual.identifier != item.identifier
            or (item.version and item.version != actual.version)
        ):
            raise ValueError("arXiv returned a different paper version")
    return entry


def _version(entry: ET.Element) -> str:
    actual = paper(_text(entry, "a:id"))
    return actual.version if actual else ""


def _version_text(version: str, total: str, date: str) -> str:
    if not version:
        return ""
    return version + (f" of {total[1:]}" if total else "") + (f" ({date})" if date else "")


def _atom_publication(entry: ET.Element, item: Paper) -> tuple[str, str]:
    doi = doi_name(_text(entry, "arxiv:doi"))
    return _text(entry, "arxiv:journal_ref"), doi if doi.casefold() != item.doi.casefold() else ""


def _publication_fields(
    item: Paper, entry: ET.Element, latest: ET.Element | None, work: dict[str, Any] | None
) -> tuple[tuple[str, str], ...]:
    candidates = [("", *_atom_publication(entry, item))]
    if latest is not None and latest is not entry and (version := _version(latest)):
        candidates.append((f" (arXiv {version})", *_atom_publication(latest, item)))
    if work:
        candidates.append((" (OpenAlex)", *indexed_publication(work, item.doi)))
    # Prefer the version read, then the latest arXiv record. Don't pair a citation with a
    # different publication's DOI when the sources disagree.
    doi_source, doi = next(((src, d) for src, _, d in candidates if d), ("", ""))
    journal_source, journal = next(
        ((src, j) for src, j, d in candidates if j and (not d or d.casefold() == doi.casefold())),
        ("", ""),
    )
    return (
        ("Journal reference" + journal_source, journal),
        ("Published DOI" + doi_source, f"[{doi}](https://doi.org/{doi})" if doi else ""),
    )


def _header(
    item: Paper,
    entry: ET.Element,
    latest: ET.Element | None,
    work: dict[str, Any] | None,
    *,
    has_html: bool,
) -> tuple[str, list[str]]:
    title = _text(entry, "a:title") or f"arXiv:{item.identifier}"
    names = [_text(author, "a:name") for author in entry.findall("a:author", _ATOM)]
    authors = ", ".join(names[:10]) + (f" (+{len(names) - 10} more)" if len(names) > 10 else "")
    version = _version(entry) or item.version
    revised = _text(entry, "a:updated")[:10]
    publication = _publication_fields(item, entry, latest, work)
    details = [
        ("Authors", authors),
        ("Submitted", _text(entry, "a:published")[:10]),
        (
            "Version",
            _version_text(version, _version(latest) if latest is not None else "", revised),
        ),
        ("Updated", revised if not version else ""),
        *publication,
    ]
    # One paragraph keeps the version, dates and authors with the DOI in a focused reading.
    facts = " · ".join(
        [f"arXiv:{item.identifier}{version}", *(f"{k}: {v}" for k, v in details if v)]
    )
    if work is None and not any(value for _, value in publication):
        facts += " · Publication lookup unavailable (OpenAlex)."
    links = [
        f"[Abstract](https://arxiv.org/abs/{item.identifier}{item.version})",
        f"[PDF]({item.pdf_url})",
        *([f"[HTML]({item.html_url})"] if has_html else []),
        f"[arXiv DOI](https://doi.org/{item.doi})",
    ]
    lines = [f"# {title}", "", facts]
    for name, value in (
        ("Subjects", _subjects(entry)),
        ("Comments", _text(entry, "arxiv:comment")),
    ):
        if value:
            lines.extend(("", f"{name}: {value}"))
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


def index_object(raw: RawResource | None) -> dict[str, Any] | None:
    if raw is None:
        return None
    try:
        obj = json.loads(raw.body)
    except ValueError:
        log.info("Could not parse optional OpenAlex response")
        return None
    return obj if isinstance(obj, dict) else None


def _index_data(
    resources: Sequence[RawResource], item: Paper
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    # Stored URLs are re-encoded when key parameters are stripped; match on the path.
    work = next(
        (r for r in resources if urlsplit(r.url).path == urlsplit(item.work_url).path), None
    )
    citing = next(
        (r for r in resources if urlsplit(r.url).path == "/works" and "cites" in r.url), None
    )
    return index_object(work), index_object(citing)


def parse(url: str, resources: Sequence[RawResource], options: ScrapeOptions) -> Document:
    item = paper(url)
    assert item is not None
    by_url = {resource.url: resource for resource in resources}
    unversioned = Paper(item.identifier)
    latest: ET.Element | None
    if item.version and (both := by_url.get(item.record_url)):
        entry, latest = _records(both, item)
    else:
        entry = _entry(by_url[item.metadata_url], item)
        latest = entry if not item.version else None
    # Captures from before 2026-12-24 hold the newest version's record as an answer of its own.
    if item.version and latest is None and unversioned.metadata_url in by_url:
        try:
            candidate = _entry(by_url[unversioned.metadata_url], unversioned)
            # A stale latest feed can lag the explicitly requested version.
            if int(_version(candidate)[1:]) < int(item.version[1:]):
                raise ValueError("Older latest-version record")
            latest = candidate
        except (ValueError, ET.ParseError):
            log.info("arXiv latest-version record unavailable")
    work, citing = _index_data(resources, item)
    title, lines = _header(item, entry, latest, work, has_html=item.html_url in by_url)
    # A PDF link reads the PDF even when an HTML edition exists (pdf-arxiv-attention).
    html = None if item.pdf else by_url.get(item.html_url)
    text = html.body.decode("utf-8", "replace") if html else ""
    lines += _author_notes(text, item.html_url + "/") + _abstract(entry)
    # Citations go right after the abstract: a paper's full text is longer than one page of
    # tool output, and an agent should see the paper's impact without paging to the end.
    lines += _cited_by(work, citing)
    warnings: tuple[str, ...] = ()
    meta: dict[str, str] = {}
    if html:
        lines += ["", _full_text(text, item.html_url)]
    elif pdf := by_url.get(item.pdf_url):
        from hearth.engine.pdf.reader import read_pdf  # noqa: PLC0415 - only for PDF reads

        read = read_pdf(pdf, first_page=options.first_page)
        lines += ["", read.markdown]
        warnings = () if item.pdf else ("arxiv_pdf_only",)
        # A long PDF is read a window of pages at a time; the reader must still be told.
        warnings += tuple(w for w in read.diagnostics.warnings if w in _PDF_WINDOW_WARNINGS)
        meta = read.meta
    result = document(url, title, "\n".join(lines), options, warnings, base_url=item.html_url + "/")
    return result.model_copy(update={"meta": meta}) if meta else result
