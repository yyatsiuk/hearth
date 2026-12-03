"""Model-level CarEdge annual maintenance schedule, without extrapolation."""

import re
from decimal import Decimal

from hearth.models import Document
from hearth.offers.cars.contracts import Batch, CarQuery, Claim, ReadTarget
from hearth.offers.cars.official.common import RecordSource, batch, claim, ref, row

_BASE = "https://caredge.com/"
_SLUG = r"[a-z0-9]+(?:-[a-z0-9]+)*"
_ANNUAL = re.compile(r"\$([0-9]{1,3}(?:,[0-9]{3})*|[0-9]{4,})(?:\.(\d{2}))?")


def maintenance_url(make: str, model: str) -> str:
    path = "/".join(
        re.sub(r"[^a-z0-9]+", "-", value.casefold()).strip("-") for value in (make, model)
    )
    return f"{_BASE}{path}/maintenance"


def _schedule(q: CarQuery, target: ReadTarget, doc: Document) -> Batch:
    if not q.make or not q.model or target.url != maintenance_url(q.make, q.model):
        return batch(target, doc, status="empty", reason="CarEdge model identity unverified.")
    subject = re.escape(f"{q.make} {q.model}")
    heading = rf"(?mi)^## {subject} Maintenance Costs\s*\n"
    if not re.search(rf"(?mi)^# {subject} Maintenance Costs\s*$", doc.markdown):
        return batch(target, doc, status="empty", reason="CarEdge model identity unverified.")
    found: dict[int, list[Claim]] = {}
    for section in re.split(heading, doc.markdown)[1:]:
        in_schedule = False
        for line in section.strip().splitlines():
            if line.startswith("#"):
                break
            if not line.startswith("|"):
                in_schedule = False
                continue
            cells = [cell.strip() for cell in line.strip("|").split("|")]
            if cells == ["Year", "Major Repair Probability", "Annual Cost"]:
                in_schedule = True
            if (
                in_schedule
                and len(cells) == 3
                and re.fullmatch(r"[1-9][0-9]?", cells[0])
                and (match := _ANNUAL.fullmatch(cells[2]))
            ):
                age = int(cells[0])
                origin = ref(target, doc, f"Maintenance Costs · Annual Cost · service year {age}")
                amount = Decimal(match[0][1:].replace(",", ""))
                found.setdefault(age, []).append(claim(origin, "maintenance_usd", amount, "USD"))
    rows = []
    for age, amounts in sorted(found.items()):
        if len({c.value for c in amounts}) == 1:
            origin = amounts[0].refs[0]
            rows.append(row(origin, str(age), (claim(origin, "service_year", age), amounts[0])))
    return batch(
        target,
        doc,
        rows,
        status="ok" if rows else "empty",
        reason="" if rows else "No model annual maintenance schedule on this read.",
    )


MAINTENANCE = RecordSource(
    "caredge_maintenance",
    lambda url: bool(re.fullmatch(rf"{_BASE}{_SLUG}/{_SLUG}/maintenance", url)),
    lambda q: (),
    _schedule,
)
