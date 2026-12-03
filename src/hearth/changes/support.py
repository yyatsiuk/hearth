"""Read the end date published for the current Kubernetes minor in its release schedule."""

from datetime import date

import yaml

from hearth.changes.models import ChangesReport, SupportEnd
from hearth.changes.runtime_reading import LIFETIME_S
from hearth.changes.runtime_releases import K8S_SCHEDULE, line_of
from hearth.models import ScrapeOptions
from hearth.ports import ScrapeEngine


def schedule_end(text: str, minor: str) -> date | None:
    # This is a small schedule of active lines. Never parse an unbounded YAML document.
    if len(text) > 64 * 1024:
        return None
    try:
        data = yaml.safe_load(text)
    except (yaml.YAMLError, ValueError, RecursionError):
        return None
    rows = data.get("schedules") if isinstance(data, dict) else None
    if isinstance(rows, list):
        for row in rows:
            if isinstance(row, dict) and row.get("release") == minor:
                value = row.get("endOfLifeDate")
                try:
                    return date.fromisoformat(str(value))
                except ValueError:
                    return None
    return None


async def with_support_end(report: ChangesReport, engine: ScrapeEngine) -> ChangesReport:
    minor = line_of("kubernetes", report.current or "")
    doc = await engine.scrape(
        K8S_SCHEDULE, ScrapeOptions(fallback=False, max_age_s=LIFETIME_S, timeout_s=5)
    )
    if doc.ok and doc.final_url == K8S_SCHEDULE and (day := schedule_end(doc.markdown, minor)):
        end = SupportEnd(minor=minor, date=day, source=K8S_SCHEDULE)
        return report.model_copy(update={"support_end": end})
    return report
