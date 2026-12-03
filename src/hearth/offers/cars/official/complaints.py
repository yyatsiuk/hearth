"""Validate the entire model-scoped response before computing a single count."""

import re
from collections import Counter, defaultdict
from datetime import date, datetime

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, StrictInt, StrictStr

from hearth.models import Document
from hearth.offers.cars.contracts import Batch, ReadTarget, Row
from hearth.offers.cars.official.common import batch, claim, parameters, ref, row


class _Payload(BaseModel):
    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)


class _Product(_Payload):
    type: str = "Vehicle"
    productYear: StrictStr | StrictInt
    productMake: StrictStr
    productModel: StrictStr


class _Complaint(_Payload):
    odiNumber: StrictStr | StrictInt
    components: StrictStr
    dateComplaintFiled: StrictStr
    dateOfIncident: StrictStr | None = None
    products: tuple[_Product, ...] | None = None


class _Response(_Payload):
    count: StrictInt = Field(ge=0, validation_alias=AliasChoices("count", "Count"))
    results: tuple[_Complaint, ...]


def _date(text: str) -> date:
    return datetime.strptime(text, "%m/%d/%Y").date() if "/" in text else date.fromisoformat(text)


type Example = tuple[date, str, date | None]


def _matches(record: _Complaint, scope: dict[str, str]) -> bool:
    return record.products is None or any(
        p.type.casefold() == "vehicle"
        and str(p.productYear) == scope["modelYear"]
        and p.productMake.casefold() == scope["make"].casefold()
        and p.productModel.casefold() == scope["model"].casefold()
        for p in record.products
    )


def _other_models(reply: _Response, scope: dict[str, str]) -> tuple[_Response, Counter[str]]:
    """Leave out reports whose products all name another model, counted by that model."""
    # NHTSA's "focus" endpoint also returns FOCUS ELECTRIC reports: 33 of 3,805 for 2012
    # (2026-11-26), and one such report used to fail the whole year.
    others: Counter[str] = Counter()
    kept = []
    for record in reply.results:
        if _matches(record, scope):
            kept.append(record)
        else:
            models = sorted({p.productModel.strip().upper() for p in record.products or ()})
            others[" / ".join(models)[:60] or "unnamed"] += 1
    return reply.model_copy(update={"results": tuple(kept), "count": len(kept)}), others


def _groups(reply: _Response, scope: dict[str, str]) -> dict[str, dict[str, Example]]:
    groups: dict[str, dict[str, Example]] = defaultdict(dict)
    dates: dict[str, Example] = {}
    for record in reply.results:
        odi, component = str(record.odiNumber), record.components.strip()
        if not re.fullmatch(r"[1-9][0-9]{0,11}", odi) or not re.fullmatch(
            r"[A-Za-z][A-Za-z0-9 ,:/&()'\-]{0,499}", component
        ):
            raise ValueError("Missing ODI or component")
        if not _matches(record, scope):
            raise ValueError("Unmatched complaint")
        example = (
            _date(record.dateComplaintFiled),
            odi,
            _date(record.dateOfIncident) if record.dateOfIncident else None,
        )
        group = groups[component]
        if dates.setdefault(odi, example) != example:
            raise ValueError("Conflicting duplicate dates")
        group[odi] = example
    return groups


def complaints(t: ReadTarget, doc: Document) -> Batch:
    reply = _Response.model_validate_json(doc.markdown)
    if len(reply.results) != reply.count:
        raise ValueError("Incomplete array")
    listed = reply.count  # the source's own total, other models included
    reply, elsewhere = _other_models(reply, parameters(t.url))
    groups = _groups(reply, parameters(t.url))
    unique = len({odi for group in groups.values() for odi in group})
    population = ref(t, doc, "results[] · distinct odiNumber; entire components field")
    totals = (
        claim(population, "total_records", reply.count, "count"),
        claim(population, "unique_reports", unique, "count"),
    )
    if not groups:
        return batch(t, doc, [row(population, t.url, totals)], total=listed)
    examples: list[Row] = []
    others: list[Row] = []
    for component, group in sorted(groups.items(), key=lambda pair: (-len(pair[1]), pair[0])):
        ordered = sorted(group.values(), key=lambda e: (e[0], int(e[1])), reverse=True)
        for i, (filed, odi, incident) in enumerate(ordered):
            evidence = ref(t, doc, f"ODI {odi} · {component}", filed)
            claims = [
                claim(evidence, "odi_id", odi),
                claim(evidence, "component", component),
                claim(evidence, "filed_date", filed.isoformat()),
            ]
            if incident:
                claims.append(claim(evidence, "incident_date", incident.isoformat()))
            if i == 0:
                basis = ref(t, doc, f"results[] · distinct odiNumber for exactly {component}")
                claims.append(claim(basis, "component_count", len(group), "count", component))
                if not examples:
                    claims.extend(totals)
            # A repeated ODI can appear under different exact published groups.
            record = row(evidence, f"complaint/{odi}", claims)
            (others if i else examples).append(record)
    return batch(
        t,
        doc,
        _distinct_rows((*examples, *others)),
        total=listed,
        reason=(
            "Counts use distinct ODI reports per entire published component label. "
            "Vehicle exposure is unknown." + _left_out(elsewhere)
        ),
    )


def _left_out(others: Counter[str]) -> str:
    if not others:
        return ""
    total = sum(others.values())
    names = ", ".join(name for name, _ in others.most_common(3))
    verb = "report names" if total == 1 else "reports name"
    return f" {total:,} {verb} another model ({names}) and are not counted."


def _distinct_rows(records: tuple[Row, ...]) -> tuple[Row, ...]:
    by_id: dict[str, Row] = {}
    for record in records:
        prior = by_id.get(record.key)
        if prior is not None:
            by_id[record.key] = record.model_copy(
                update={
                    "claims": tuple(dict.fromkeys((*prior.claims, *record.claims))),
                    "refs": tuple(dict.fromkeys((*prior.refs, *record.refs))),
                }
            )
        else:
            by_id[record.key] = record
    return tuple(by_id.values())
