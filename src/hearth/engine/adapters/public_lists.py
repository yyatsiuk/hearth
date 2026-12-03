"""openFDA drug shortage reports and PubMed searches as one line per item, and openFDA's
answer for a search that matches nothing.

docs/DESIGN.md section 6, Publisher records for evidence. openFDA answers HTTP 404 with
`{"error": {"code": "NOT_FOUND", "message": "No matches found!"}}` when a search matches
nothing, and a reader showed that as a broken request (`NOT_FOUND (http_404)`, "Review the
request parameters") for "is amoxicillin on the shortage list" (health run, 2026-11-26).
For openFDA's records it is the answer: no record matches.
"""

from __future__ import annotations

import json
from typing import Any

from hearth.engine.adapters.official_data import obj
from hearth.engine.adapters.official_text import Summary, excerpt
from hearth.engine.adapters.official_urls import Record
from hearth.engine.direct.client import RawResource

_WHAT = {
    "fda_label": "drug label",
    "fda_recalls": "drug recall report",
    "fda_shortages": "drug shortage report",
}
_FILTERS = (
    "Check the search's names and dates (spelling, a brand against a generic name) before "
    "concluding that no such record exists."
)


def openfda_empty(raw: RawResource) -> bool:
    """Whether an openFDA answer is its "no matches" reply rather than a failure."""
    if raw.status != 404:
        return False
    try:
        error = json.loads(raw.body).get("error", {})
    except (ValueError, AttributeError):
        return False
    return isinstance(error, dict) and error.get("code") == "NOT_FOUND"


def no_match(record: Record) -> Summary:
    what = _WHAT.get(record.kind, "record")
    return Summary(
        f"openFDA · no {what} matches",
        (f"openFDA has no {what} matching this search: {record.key}", _FILTERS),
        ("search",),
    )


def _day(value: str) -> str:
    """openFDA's shortage dates are month/day/year."""
    month, _, rest = value.partition("/")
    day, _, year = rest.partition("/")
    if month.isdigit() and day.isdigit() and year.isdigit():
        return f"{year}-{int(month):02d}-{int(day):02d}"
    return value


def shortages(_record: Record, body: bytes) -> Summary:
    data = obj(body)
    rows: list[dict[str, Any]] = data["results"]
    total = data.get("meta", {}).get("results", {}).get("total", len(rows))
    updated = data.get("meta", {}).get("last_updated", "date not supplied")
    fields = [
        f"FDA drug shortage reports (openFDA) · {total} matching · data updated {updated} · "
        "most recently updated first"
    ]
    for row in rows[:12]:
        parts = (
            row.get("status"),
            f"updated {_day(str(row.get('update_date', '')))}" if row.get("update_date") else "",
            row.get("presentation") or row.get("generic_name"),
            row.get("company_name"),
            f"availability: {row['availability']}" if row.get("availability") else "",
            f"reason: {excerpt(str(row['shortage_reason']), 160)}"
            if row.get("shortage_reason")
            else "",
            f"first posted {_day(str(row['initial_posting_date']))}"
            if row.get("initial_posting_date")
            else "",
        )
        fields.append(" · ".join(filter(None, parts)))
    if total > min(len(rows), 12):
        fields.append(f"{total - min(len(rows), 12)} more reports of this search left out.")
    return Summary("FDA drug shortage reports", tuple(fields), ("status", "update date"))


def pubmed(record: Record, first: RawResource, summaries: RawResource | None) -> Summary:
    """PubMed's search (esearch) and the summaries of its first records (esummary), in the
    search's order: newest first when it sorted by publication date."""
    found = obj(first.body)["esearchresult"]
    ids = [str(i) for i in found["idlist"]]
    fields = [
        f"PubMed search · {found['count']} matching · {found.get('querytranslation', record.key)}"
    ]
    result = obj(summaries.body).get("result", {}) if summaries and summaries.status == 200 else {}
    for pmid in ids:
        item = result.get(pmid)
        if not isinstance(item, dict):
            fields.append(f"PMID {pmid} (no summary returned)")
            continue
        doi = next((a["value"] for a in item.get("articleids", []) if a.get("idtype") == "doi"), "")
        fields.append(
            " · ".join(
                filter(
                    None,
                    (
                        f"[PMID {pmid}](https://pubmed.ncbi.nlm.nih.gov/{pmid}/)",
                        item.get("pubdate"),
                        item.get("fulljournalname") or item.get("source"),
                        excerpt(str(item.get("title", "")), 240),
                        f"DOI {doi}" if doi else "",
                    ),
                )
            )
        )
    if not ids:
        fields.append("No PubMed record matched this search.")
    return Summary("PubMed search", tuple(fields), ("PMID", "publication date", "journal"))


def release(record: Record, body: bytes) -> Summary:
    """GitHub's latest release of a repository: its tag, name, date and the notes' opening.

    Read as JSON, the record was one long line an evidence reply could not show (research
    run, "current stable version" of a project, 2026-11-26).
    """
    data = obj(body)
    tag = str(data["tag_name"])
    published = str(data.get("published_at") or data.get("created_at") or "date not supplied")
    head = f"GitHub latest release · {record.key} · {tag} · published {published[:10]}"
    fields = [head]
    if name := data.get("name"):
        fields.append(f"Release name: {name}")
    if link := data.get("html_url"):
        fields.append(f"[Release notes]({link})")
    if notes := str(data.get("body") or "").strip():
        fields.append(excerpt(notes, 1500))
    return Summary(f"{record.key} {tag}", tuple(fields), ("tag", "published", "notes"))


def register_search(record: Record, body: bytes) -> Summary:
    """The Register's documents for a search, newest first, with the window it covers; an empty
    window is the answer, said in words."""
    data = obj(body)
    rows: list[dict[str, Any]] = data.get("results") or []
    count = int(data.get("count", len(rows)))
    window = f" · published {record.key}" if record.key else ""
    fields = [f"Federal Register document search · {count} documents{window} · newest first"]
    for row in rows[:15]:
        agencies = ", ".join(a.get("name", "") for a in row.get("agencies", []) if a.get("name"))
        fields.append(
            " · ".join(
                filter(
                    None,
                    (
                        str(row.get("publication_date", "")),
                        str(row.get("type", "")),
                        excerpt(str(row.get("title", "")), 200),
                        f"document {row['document_number']}" if row.get("document_number") else "",
                        agencies,
                        f"[link]({row['html_url']})" if row.get("html_url") else "",
                    ),
                )
            )
        )
    if not rows:
        fields.append("No document matched this search in this window.")
    elif count > len(rows[:15]):
        fields.append(f"{count - len(rows[:15])} more documents of this search left out.")
    return Summary("Federal Register document search", tuple(fields), ("date", "type", "title"))


def repositories(record: Record, body: bytes) -> Summary:
    """GitHub's repository search: one line per repository, owner/name first, as ranked."""
    data = obj(body)
    items: list[dict[str, Any]] = data.get("items") or []
    fields = [f"GitHub repository search · {data.get('total_count', len(items))} matching"]
    for item in items[:10]:
        fields.append(
            f"{item['full_name']} · {excerpt(str(item.get('description') or ''), 160)} · "
            f"{item.get('stargazers_count', 0)} stars"
        )
    if not items:
        fields.append("No repository matched.")
    return Summary(f"GitHub search · {record.key}", tuple(fields), ("repository",))
