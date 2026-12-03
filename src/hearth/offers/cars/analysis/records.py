"""Group public complaint records without carrying their free-form narratives."""

from collections import defaultdict
from datetime import date

from hearth.offers.cars.contracts import Ref, Row

from .evidence import claims, event_date, refs, sourced

_EXAMPLE_FIELDS = frozenset({"odi_id", "filed_date", "incident_date", "component"})


def record_order(row: Row) -> tuple[int, str]:
    return -(event_date(row) or date.min).toordinal(), row.key


def complaint_groups(rows: tuple[Row, ...]) -> tuple[Row, ...]:
    if groups := tuple(row for row in rows if claims(row, "component_count")):
        # The official adapter has already validated and aggregated the full payload.
        # Keep its examples and original population claims, including duplicate ODI counts.
        return groups
    observations: dict[str, dict[str, Row]] = defaultdict(dict)
    total = 0
    for row in sorted(rows, key=record_order):
        ids = claims(row, "odi_id")
        components = claims(row, "component")
        if len(ids) != 1 or len(components) != 1:
            continue
        label, odi = str(components[0].value), str(ids[0].value)
        if not label.strip() or not odi.isascii() or not odi.isdecimal():
            continue
        observations[label].setdefault(odi, row)
        total += 1
    if total == 0:
        return rows
    ids_seen = {odi for group in observations.values() for odi in group}
    grouped = sorted(observations.items(), key=lambda item: (-len(item[1]), item[0]))
    result: list[Row] = []
    reads = _read_refs(rows, "ODI records grouped by entire components string")
    for label, group in grouped:
        example = max(
            group.items(), key=lambda item: (event_date(item[1]) or date.min, int(item[0]), item[0])
        )[1]
        evidence = _read_refs(tuple(group.values()), f"ODI components exactly {label}")
        example_claims = tuple(c for c in example.claims if c.field in _EXAMPLE_FIELDS)
        group_claims = [sourced("component_count", len(group), evidence, "count", label)]
        if not result:
            group_claims.extend(
                (
                    sourced("total_records", total, reads, "count"),
                    sourced("unique_reports", len(ids_seen), reads, "count"),
                    sourced(
                        "report_scope",
                        "Reports received by NHTSA, grouped by exact component "
                        "strings. No exposure denominator for a failure rate.",
                        reads,
                    ),
                )
            )
        result.append(
            Row(
                key=f"complaints/{label}",
                kind="record",
                refs=example.refs,
                claims=(*example_claims, *group_claims),
            )
        )
    return tuple(result)


def _read_refs(rows: tuple[Row, ...], locator: str) -> tuple[Ref, ...]:
    return tuple(dict.fromkeys(ref.model_copy(update={"locator": locator}) for ref in refs(rows)))
