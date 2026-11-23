"""Read the release date, headline text and table headings from the BLS publication itself."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

from lxml import etree, html

from hearth.engine.adapters.official_text import Summary, flat
from hearth.engine.adapters.official_urls import Record

TABLE5 = "https://www.bls.gov/news.release/cpi.t05.htm"


@dataclass(frozen=True, slots=True)
class PriceChanges:
    title: str
    annual: tuple[str, ...]
    detail: tuple[str, ...]


def price_changes(body: bytes) -> PriceChanges:
    """Distinguish chained from all-items CPI-U and monthly from annual changes."""
    try:
        tree = html.fromstring(body)
    except etree.ParserError as exc:
        raise ValueError("Invalid BLS CPI table") from exc
    table = tree.xpath('//table[@id="cpipress5"]')[0]
    title = flat(table.xpath("string(caption)"))
    labels = {h.get("id"): flat(" ".join(h.itertext())) for h in table.xpath("thead//th[@id]")}
    annual, detail = [], []
    for row in reversed(table.xpath("tbody/tr")):
        month = flat(row.xpath("string(th)"))
        if not re.fullmatch(r"[A-Z][a-z]+ \d{4}", month):
            continue
        for cell in row.xpath("td"):
            headings = [labels[k] for k in cell.get("headers", "").split() if k in labels]
            value = flat(cell.text_content())
            if len(headings) != 2:
                raise ValueError("Missing CPI change column headings")
            if headings == ["Unadjusted 12-month percent change", "CPI-U"]:
                if value in {"-", "—"}:
                    annual.append(f"{month} 12-month change unavailable (CPI-U).")
                elif re.fullmatch(r"-?\d+(?:\.\d+)?", value):
                    annual.append(
                        f"{month} 12-month change: {value}% (unadjusted all-items CPI-U)."
                    )
                else:
                    raise ValueError("Unexpected CPI change value")
            else:
                detail.append(f"{month} · {' · '.join(headings)}: {value}")
    if not annual or not title:
        raise ValueError("Missing monthly CPI-U comparisons")
    return PriceChanges(title, tuple(annual), tuple(detail))


def release(record: Record, body: bytes) -> Summary:
    if record.key.endswith("/cpi.t05.htm"):
        changes = price_changes(body)
        return Summary(
            changes.title,
            (*changes.annual[:12], *changes.detail[:36]),
            ("Recent CPI-U and C-CPI-U changes",),
        )
    try:
        tree = html.fromstring(body)
    except etree.ParserError as exc:
        raise ValueError("Invalid BLS release page") from exc
    if record.key == "/cpi/latest-numbers.htm":
        fields = []
        groups = tree.xpath('//*[@id="latest-numbers"]/div[span[@class="title"]]')
        for group in groups:
            label = flat(group.xpath('string(span[@class="title"])'))
            for cell in group.xpath('p/span[@class="data-text"][@title]'):
                fields.append(f"{label} {cell.get('title')}: {flat(cell.text_content())}")
        if not fields:
            raise ValueError("No labelled BLS latest numbers")
        return Summary("BLS latest CPI numbers", tuple(fields), ("CPI series",))
    if record.key.endswith("cpi.t01.htm"):
        return _all_items(tree)
    text = tree.xpath('string(//*[@id="bodytext"]//pre[1])')
    release_id = re.search(r"\bUSDL-\d{2}-\d+\b", text[:420])
    date = re.search(r"\b[A-Z][a-z]+ \d{1,2}, 20\d\d\b", text[:420])
    filename = record.key.rsplit("/", 1)[1]
    topic = "CONSUMER PRICE INDEX" if filename.startswith("cpi") else "THE EMPLOYMENT SITUATION"
    heading = re.search(
        rf"^\s*{topic}\s*[-\u2013\u2014]{{1,2}}\s*[A-Z]+ 20\d\d\s*$", text, re.I | re.M
    )
    if not date or not release_id or not heading:
        raise ValueError("Unrecognized BLS news release")
    if "/archives/" in record.key:
        issued = datetime.strptime(date[0], "%B %d, %Y").date()
        if not filename.endswith(issued.strftime("_%m%d%Y.htm")):
            raise ValueError("BLS archive date differs from the published dateline")
    paragraphs = [flat(x) for x in re.split(r"\n\s*\n", text[heading.end() :]) if flat(x)]
    if not paragraphs:
        raise ValueError("No release text")
    return Summary(
        flat(heading[0]),
        (f"BLS · released {date[0]} · {release_id[0]}", *paragraphs),
        ("Release summary",),
    )


def _all_items(tree: html.HtmlElement) -> Summary:
    table = tree.xpath('//table[@id="cpipress1"]')[0]
    caption = flat(table.xpath("string(caption)"))
    rows = table.xpath("tbody/tr")
    row = next((r for r in rows if flat(r.xpath("string(th)")) == "All items"), None)
    if row is None or not caption:
        raise ValueError("Missing CPI all-items table row")
    labels = {h.get("id"): flat(" ".join(h.itertext())) for h in table.xpath("thead//th[@id]")}
    fields = []
    for cell in row.xpath("td"):
        headings = [
            labels[k] for k in cell.get("headers", "").split() if k != row.xpath("string(th/@id)")
        ]
        if not headings:
            raise ValueError("Missing CPI column headings")
        fields.append("All items · " + " · ".join(headings) + ": " + flat(cell.text_content()))
    if not fields:
        raise ValueError("Missing CPI values")
    return Summary(caption, tuple(fields), tuple(flat(r.xpath("string(th)")) for r in rows))
