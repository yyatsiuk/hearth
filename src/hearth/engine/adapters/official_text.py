"""Bounded summaries of publisher records. Keep atomic values, dates and section boundaries."""

from __future__ import annotations

from xml.etree.ElementTree import Element

from defusedxml.ElementTree import fromstring

from hearth.engine.adapters.official_queries import Summary
from hearth.engine.adapters.official_urls import Record

FIELD_CHARS = 4950

__all__ = ["FIELD_CHARS", "Summary", "excerpt", "flat", "label", "pubmed", "text", "treasury"]


def flat(value: str) -> str:
    return " ".join(value.split())


def excerpt(value: str, size: int) -> str:
    value = flat(value)
    return value if len(value) <= size else value[:size].rsplit(" ", 1)[0] + " […]"


def text(node: Element | None) -> str:
    return "" if node is None else flat("".join(node.itertext()))


def _attr(root: Element, tag: str, name: str) -> str:
    child = root.find("{*}" + tag)
    return "" if child is None else child.get(name, "")


def _narrative(node: Element) -> str:
    """SPL narrative may mix inline markup, paragraphs, lists and dosage tables."""
    if node.tag.rsplit("}", 1)[-1] == "tr":
        cells = (flat(" ".join(cell.itertext())) for cell in node)
        return "\n" + " | ".join(filter(None, cells)) + "\n"
    parts = [node.text or ""]
    for child in node:
        block = child.tag.rsplit("}", 1)[-1] in {"item", "paragraph", "br"}
        if block:
            parts.append("\n")
        parts.append(_narrative(child))
        if block:
            parts.append("\n")
        parts.append(child.tail or "")
    return "".join(parts)


def label(record: Record, body: bytes, expected_version: str | None = None) -> Summary:
    root: Element = fromstring(body)
    if _attr(root, "setId", "root").lower() != record.key:
        raise ValueError("Missing matching DailyMed label")
    title = text(root.find("{*}title"))
    effective = _attr(root, "effectiveTime", "value")
    version = _attr(root, "versionNumber", "value")
    if expected_version is not None and expected_version != version:
        raise ValueError("The current label does not match the requested version")
    fields = [f"DailyMed SPL set ID {record.key} · version {version} · effective {effective}"]
    sections: list[str] = []
    for section in root.iterfind(".//{*}section"):
        name = text(section.find("{*}title")) or _attr(section, "code", "displayName")
        if name:
            sections.append(name)
        content = section.find("{*}text")
        if content is None:
            continue
        # Keep the age/weight in the same row as its directions, also when a table
        # follows introductory prose. Omit a long section whole to avoid partial doses.
        value = "\n".join(line for s in _narrative(content).splitlines() if (line := flat(s)))
        if value and len(value) <= 1800 and sum(map(len, fields)) + len(value) < 4700:
            fields.append(f"## {name}\n{value}")
    if not title or not effective or len(fields) < 2:
        raise ValueError("No dated label sections")
    return Summary(title, tuple(fields), tuple(dict.fromkeys(sections)))


def pubmed(record: Record, body: bytes) -> Summary:
    root: Element = fromstring(body)
    article = root.find("PubmedArticle/MedlineCitation")
    if article is None or article.findtext("PMID") != record.key:
        raise ValueError("No matching PubMed article")
    title = text(article.find("Article/ArticleTitle"))
    journal = text(article.find("Article/Journal/Title"))
    date = article.find("Article/ArticleDate")
    if date is None:
        date = article.find("Article/Journal/JournalIssue/PubDate")
    if not title or date is None:
        raise ValueError("No dated PubMed citation")
    fields = [f"PubMed PMID {record.key} · {journal} · {'-'.join(text(d) for d in date)}"]
    for identifier in root.findall("PubmedArticle/PubmedData/ArticleIdList/ArticleId"):
        if identifier.get("IdType") in {"doi", "pmc"}:
            fields.append(f"{identifier.get('IdType')}: {text(identifier)}")
    authors = [
        text(a.find("LastName")) or text(a.find("CollectiveName"))
        for a in article.findall("Article/AuthorList/Author")
    ]
    if authors:
        fields.append(
            "Authors: " + ", ".join(authors[:12]) + (" and others" if len(authors) > 12 else "")
        )
    abstracts = article.findall("Article/Abstract/AbstractText")
    sections = tuple(a.get("Label") or "Abstract" for a in abstracts)

    # A limited summary should reach the findings before it spends its budget on background.
    def results_first(node: Element) -> bool:
        return "RESULTS" not in {node.get("NlmCategory"), (node.get("Label") or "").upper()}

    for abstract in sorted(abstracts, key=results_first):
        name = abstract.get("Label") or "Abstract"
        value = text(abstract)
        if sum(map(len, fields)) < 3800:
            fields.append(f"## {name}\n{excerpt(value, 1800)}")
    rights = text(article.find("Article/Abstract/CopyrightInformation"))
    if rights:
        fields.append(excerpt(rights, 300))
    return Summary(title, tuple(fields), tuple(sections or ["Citation"]))


def treasury(record: Record, body: bytes) -> Summary:
    root: Element = fromstring(body)
    rows = []
    terms: dict[str, None] = {}
    for props in root.iterfind(".//{*}properties"):
        date = props.findtext("{*}NEW_DATE", "")[:10]
        if not date or not date.replace("-", "").startswith(record.key):
            continue
        values = {}
        for entry in props:
            tag = entry.tag.split("}")[-1]
            if tag.startswith("BC_") and not tag.endswith("DISPLAY"):
                name = tag[3:].replace("_", ".").replace("MONTH", " mo").replace("YEAR", " yr")
                terms[name] = None
                values[name] = text(entry) or "—"
        if values:
            rows.append((date, values))
    if not rows:
        raise ValueError("No Treasury observations in requested period")
    ordered = sorted(rows, key=lambda row: row[0], reverse=True)
    # Keep each rate with its tenor and date even when evidence quotes only one row.
    lines = [
        date
        + " · "
        + ", ".join(
            f"{term} {value}%" if value != "—" else f"{term} —" for term, value in values.items()
        )
        for date, values in ordered[:31]
    ]
    return Summary(
        "U.S. Treasury daily par yield curve",
        (
            f"Treasury par yields · {record.key} · latest {ordered[0][0]} · {len(rows)} dates"
            + (" · latest observations shown" if len(rows) > 31 else ""),
            *lines,
        ),
        tuple(terms),
    )
