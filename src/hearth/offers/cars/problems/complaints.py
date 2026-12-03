"""Enrich verified ODI groups without returning any free text from an owner."""

import json
import re
from collections import defaultdict
from collections.abc import Iterable
from datetime import date

from hearth.models import Document
from hearth.offers.cars.contracts import Batch, CarQuery, Claim, ReadTarget, Ref
from hearth.offers.cars.official.common import batch, claim, ref, row
from hearth.offers.cars.official.complaints import _groups, _Response
from hearth.offers.cars.official.nhtsa import NHTSA

# Only our own phrases leave the parser. Select a symptom from an affirmative clause.
_SYMPTOMS = tuple(
    (re.compile(pattern, re.I), text)
    for pattern, text in (
        (
            r"\b(?:bubbles?|bulges?) (?:on|in) (?:the |a |tire )?sidewalls?\b",
            "reported bubbles on a tire sidewall",
        ),
        (r"\bsidewall (?:failures?|ruptures?|blowouts?|damage)\b", "reported tire sidewall damage"),
        (r"\b(?:shudder(?:ed|ing|s)?|judder(?:ed|ing|s)?)\b", "reported shuddering"),
        (
            r"\b(?:transmission|clutch) (?:was |is )?slipp(?:ed|ing)\b",
            "reported slipping in the drivetrain",
        ),
        (
            r"\b(?:would|could|did) not (?:go into|shift into|engage) (?:gear|reverse|drive)\b",
            "could not engage a gear",
        ),
        (r"\b(?:jerk(?:ed|ing|s)|lurch(?:ed|ing|es))\b", "reported a jerking motion"),
        (r"\b(?:engine|car|vehicle) (?:suddenly )?stall(?:ed|s)\b", "reported a stall"),
        (
            r"\b(?:lost (?:motive |all |engine )?power|loss of (?:motive |engine )?power)\b"
            r"(?! (?:steering|assist|brak|window|door))",
            "reported a loss of power",
        ),
        (r"\b(?:caught (?:on )?fire|burst into flames)\b", "reported a fire"),
        (
            r"\b(?:battery (?:was )?(?:replaced|failed)|replaced the battery)\b",
            "described a battery failure or replacement",
        ),
        (
            r"\b(?:unable to charge|would not charge|stopped charging)\b",
            "could not charge the vehicle",
        ),
        (r"\b(?:brake pedal (?:went|sank) to the floor)\b", "reported the brake pedal sinking"),
        (
            r"\b(?:lost power steering|loss of power steering)\b",
            "reported a loss of steering assist",
        ),
        (r"\b(?:windshield (?:cracked|shattered))\b", "reported windshield damage"),
        (
            r"\b(?:check engine light|warning light) (?:came on|illuminated|appeared)\b",
            "reported a warning light",
        ),
        (r"\b(?:would not start|failed to start|wouldn't start)\b", "could not start the vehicle"),
        (
            r"\b(?:screen went black|screen (?:froze|went blank))\b",
            "reported a blank or frozen display",
        ),
    )
)
_UNCERTAIN = re.compile(
    r"\b(?:may|might|could have|could cause|risk|no|never|without|prevent|if|recall|ruled out|"
    r"dealer|other vehicles|some vehicles|concerned|worried|heard|denied|avoid|possible)\b",
    re.I,
)


_SAFE_PHRASES = {text for _, text in _SYMPTOMS} | {
    "reported a crash",
    "reported a fire",
}


def _symptom(record: dict[str, object]) -> str | None:
    symptom = record.get("symptom")
    if isinstance(symptom, str) and symptom in _SAFE_PHRASES:
        return symptom
    story = record.get("summary")
    if isinstance(story, str):
        for clause in re.split(r"[.!?;\n]", story[:5000]):
            if _UNCERTAIN.search(clause):
                continue
            for pattern, text in _SYMPTOMS:
                if match := pattern.search(clause):
                    rest = clause[: match.start()] + " " + clause[match.end() :]
                    if not re.search(r"\b(?:not|didn't|wasn't|no longer)\b", rest, re.I):
                        return text
    if record.get("fire") is True:
        return "reported a fire"
    return "reported a crash" if record.get("crash") is True else None


def _incident_counts(records: list[dict[str, object]], source: Ref) -> list[Claim]:
    values = []
    for key, field in (
        ("crash", "crashes"),
        ("fire", "fires"),
        ("numberOfInjuries", "injuries"),
        ("numberOfDeaths", "deaths"),
    ):
        by_odi: dict[str, int] = {}
        for item in records:
            value = item.get(key)
            expected = bool if key in {"crash", "fire"} else int
            if type(value) is not expected or not isinstance(value, int) or value < 0:
                break
            if by_odi.setdefault(str(item["odiNumber"]), int(value)) != value:
                break
        else:
            values.append(claim(source, field, sum(by_odi.values()), "count"))
    return values


def _examples(
    records: list[dict[str, object]], groups: set[str], t: ReadTarget, doc: Document
) -> list[Claim]:
    candidates: dict[str, list[tuple[date, int, str]]] = defaultdict(list)
    for item in records:
        group = str(item["components"]).strip()
        if group not in groups or not (phrase := _symptom(item)):
            continue
        filed = str(item["dateComplaintFiled"])
        if "/" in filed:
            month, day, year = map(int, filed.split("/"))
            when = date(year, month, day)
        else:
            when = date.fromisoformat(filed)
        candidates[group].append((when, int(str(item["odiNumber"])), phrase))
    examples = []
    for group, items in candidates.items():
        seen: set[int] = set()
        phrases: set[str] = set()
        ordered = sorted(items, reverse=True)
        # Prefer a different symptom for the second example; both must be distinct reports.
        for distinct in (True, False):
            for when, odi, phrase in ordered:
                if len(seen) == 2 or odi in seen or (distinct and phrase in phrases):
                    continue
                evidence = ref(t, doc, f"ODI {odi}", when)
                examples.append(claim(evidence, "example", phrase, qualifier=group))
                seen.add(odi)
                phrases.add(phrase)
    return examples


class ProductQuery(CarQuery):
    """A verified shared ODI product may publish a trim-specific request address."""

    lookup_model: str
    product_models: tuple[str, ...]


def complaint_urls(q: CarQuery) -> Iterable[str]:
    selector = q.model_copy(update={"model": q.lookup_model}) if isinstance(q, ProductQuery) else q
    return (t.url for t in NHTSA.targets(selector))


def summarize(q: CarQuery, t: ReadTarget, doc: Document) -> Batch:
    # The Focus endpoint includes Focus Electric complaints. Validate the full envelope before
    # excluding only records whose explicit products all identify a different vehicle.
    if t.url not in complaint_urls(q):
        raise ValueError("complaint selector changed")
    payload = json.loads(doc.markdown)
    reply = _Response.model_validate(payload)
    if reply.count != len(reply.results):
        raise ValueError("incomplete complaint array")
    scope = (
        str(q.years[0]) if q.years else "",
        (q.make or "").casefold(),
        (q.model or "").casefold(),
    )
    names = {scope[2]}
    if isinstance(q, ProductQuery):
        names.update(m.casefold() for m in q.product_models)
    records = []
    accepted = []
    for parsed, raw in zip(reply.results, payload["results"], strict=True):
        if not parsed.products or any(
            not p.productMake.strip()
            or not p.productModel.strip()
            or not str(p.productYear).strip()
            for p in parsed.products
        ):
            raise ValueError("missing complaint product identity")
        if any(
            p.type.casefold() == "vehicle"
            and str(p.productYear) == scope[0]
            and p.productMake.casefold() == scope[1]
            and p.productModel.casefold() in names
            for p in parsed.products
        ):
            records.append(raw)
            # Product membership was checked above, including verified names sharing one ODI ID.
            # The official grouper now needs only the ODI dates, component and identifier.
            accepted.append(parsed.model_copy(update={"products": None}))
    # Preserve the official complaint parser's exact component labels and duplicate-ID checks.
    grouped = _groups(
        reply.model_copy(update={"results": tuple(accepted)}),
        dict(zip(("modelYear", "make", "model"), scope, strict=True)),
    )
    source = ref(t, doc, "Distinct odiNumber; crash, fire, numberOfInjuries, numberOfDeaths")
    unique = len({odi for group in grouped.values() for odi in group})
    totals = [
        claim(source, "total_records", len(records), "count"),
        claim(source, "unique_reports", unique, "count"),
    ]
    groups = [
        claim(source, "component_count", len(items), "count", label)
        for label, items in sorted(grouped.items(), key=lambda entry: (-len(entry[1]), entry[0]))[
            :3
        ]
    ]
    details = _incident_counts(records, source)
    examples = _examples(records, {c.qualifier for c in groups if c.qualifier}, t, doc)
    return batch(
        t,
        doc,
        (row(source, t.url, (*totals, *groups, *details, *examples)),),
        total=reply.count,
        reason=f"Kept {len(records)} of {reply.count} records by exact year, make and model.",
    )
