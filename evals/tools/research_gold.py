"""Re-open every accepted page in an independent HEARTH_HOME; fail if a gold pattern has drifted."""

import argparse
import asyncio
import json
import re
from pathlib import Path
from typing import Any

from research_cases import tasks
from research_score import matches

from hearth.daemon.client import ServiceClient
from hearth.models import Document, ScrapeOptions
from hearth.tools.requests import ScrapeRequest


def check(document: Document, fact: dict[str, Any]) -> bool:
    if not document.ok:
        return False
    text = document.markdown
    if page := fact.get("page"):
        total = int(document.meta.get("pdf_pages") or document.stats.pages or 0)
        if total <= 100:
            return False
        page_body = re.search(
            rf"<!-- page {page}(?: \(OCR\))? -->\n(.*?)(?=<!-- page \d+|\Z)", text, re.S
        )
        if not page_body:
            return False
        text = page_body[1]
    return matches(fact, text)


async def verify(cases: Path, out: Path) -> bool:
    seen: dict[tuple[str, int], Document] = {}
    ok = True
    with out.open("w") as log:
        async with ServiceClient() as client:
            for task in tasks(cases):
                for fact in task["facts"]:
                    page = fact.get("page", 1)
                    for url in fact["urls"]:
                        if (url, page) not in seen:
                            seen[url, page] = await client.scrape(
                                ScrapeRequest(
                                    url=url,
                                    cwd=str(Path.cwd()),
                                    options=ScrapeOptions(first_page=page, fallback=False),
                                )
                            )
                        doc = seen[url, page]
                        passed = check(doc, fact)
                        ok &= passed
                        log.write(
                            json.dumps(
                                {
                                    "id": task["id"],
                                    "url": url,
                                    "page": page,
                                    "checked": doc.fetched_at.isoformat(),
                                    "status": doc.status,
                                    "matched": passed,
                                    "pdf_pages": (
                                        int(doc.meta.get("pdf_pages") or doc.stats.pages or 0)
                                        if "page" in fact
                                        else None
                                    ),
                                }
                            )
                            + "\n"
                        )
                        log.flush()
    return ok


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, default=Path("evals/research/cases.yaml"))
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    raise SystemExit(0 if asyncio.run(verify(args.cases, args.out)) else 1)
