"""Rescore reader exports and reproduce a matched comparison from shareable per-case scores."""

import argparse
import csv
import hashlib
import json
from collections.abc import Iterable, Sequence
from math import ceil
from pathlib import Path
from statistics import mean, median
from typing import TextIO

from pydantic import Field, model_validator

from hearth.evalkit.cases import Case, load_cases
from hearth.evalkit.runner import OutputMetadata
from hearth.evalkit.score import score
from hearth.models import Frozen, Status


class Observation(Frozen):
    reader: str = Field(min_length=1, pattern=r"^[\w.-]+$")
    case_id: str
    fingerprint: str
    capture_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    status: Status | None = None
    url_in_metadata: bool | None = None
    failed_structure_indices: str | None = None
    exact_status: bool | None = None
    returned: bool | None = None
    full_pass: bool | None = None
    recall: float | None = Field(default=None, ge=0, le=1)
    structure: float | None = Field(default=None, ge=0, le=1)
    noise: float | None = Field(default=None, ge=0, le=1)
    ms: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def check_observation(self) -> "Observation":
        required = (self.capture_sha256, self.returned, self.url_in_metadata, self.exact_status)
        metrics = (
            self.recall,
            self.structure,
            self.noise,
            self.ms,
            self.full_pass,
            self.failed_structure_indices,
        )
        if self.status is None and any(value is not None for value in required + metrics):
            raise ValueError("Unobserved case has scores")
        if self.status is not None and any(value is None for value in required):
            raise ValueError("Observed case has incomplete scores")
        return self


def observe(case: Case, name: str, directory: Path) -> Observation:
    key = {"reader": name, "case_id": case.id, "fingerprint": case.fingerprint}
    body = directory / f"{case.id}.md"
    metadata = directory / f"{case.id}.json"
    if not metadata.is_file() and not body.is_file():
        return Observation(**key)
    if not metadata.is_file():
        raise ValueError(f"{name}/{case.id}: body without request metadata")
    raw_meta = metadata.read_bytes()
    data = json.loads(raw_meta)
    meta = OutputMetadata.model_validate(data)
    if (
        "status" not in meta.model_fields_set
        or data.get("url", case.url) != case.url
        or (data.get("id", case.id) != case.id and "url" not in data)
    ):
        raise ValueError(f"{name}/{case.id}: missing status or mismatched request identity")
    if not body.is_file() and (meta.status == "ok" or not (meta.error or meta.execution_failure)):
        raise ValueError(f"{name}/{case.id}: missing body without a recorded failure")
    raw_body = body.read_bytes() if body.is_file() else b""
    result = score(
        case,
        raw_body.decode("utf-8-sig"),
        status=meta.status,
        block_kind=meta.block_kind or (meta.block.kind if meta.block else None),
        error=meta.execution_failure or (meta.error if case.expect != "error" else None),
    )
    digest = hashlib.sha256(raw_meta + b"\x00" + raw_body).hexdigest()
    return Observation(
        **key,
        capture_sha256=digest,
        status=result.status,
        exact_status=result.status_ok,
        returned=result.returned,
        full_pass=result.passed if case.expect == "ok" else None,
        url_in_metadata="url" in data,
        failed_structure_indices="|".join(result.failed_structure) or None,
        recall=result.recall if result.recall_defined else None,
        structure=result.structure if result.structure_defined else None,
        noise=result.noise if result.noise_defined else None,
        ms=meta.ms if "ms" in meta.model_fields_set else None,
    )


def write_scores(stream: TextIO, rows: Iterable[Observation]) -> None:
    writer = csv.DictWriter(stream, fieldnames=list(Observation.model_fields), lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow(row.model_dump())


def read_scores(stream: TextIO) -> list[Observation]:
    reader = csv.DictReader(stream)
    if reader.fieldnames != list(Observation.model_fields):
        raise ValueError("Unexpected score columns")
    return [
        Observation.model_validate({k: v if v != "" else None for k, v in row.items()})
        for row in reader
    ]


def pct(values: Iterable[float | None]) -> str:
    defined = [v for v in values if v is not None]
    return f"{mean(defined):.1%} ({len(defined)})" if defined else "—"


def line(*cells: object) -> str:
    return "| " + " | ".join(str(c) for c in cells) + " |"


def header(*cells: str) -> list[str]:
    return [line(*cells), line(*(["---"] * len(cells)))]


type Groups = dict[str, dict[str, Observation]]


def group_scores(cases: Sequence[Case], scores: Sequence[Observation]) -> Groups:
    index = {c.id: c for c in cases}
    groups: Groups = {}
    for s in scores:
        group = groups.setdefault(s.reader, {})
        if (
            s.case_id in group
            or s.case_id not in index
            or index[s.case_id].fingerprint != s.fingerprint
        ):
            raise ValueError(f"Duplicate, unknown or changed case: {s.reader}/{s.case_id}")
        case = index[s.case_id]
        if s.status is not None and (
            (s.full_pass is not None) != (case.expect == "ok")
            or (s.recall is not None) != bool(case.needles)
        ):
            raise ValueError(f"Incomplete or inapplicable scores: {s.reader}/{s.case_id}")
        group[s.case_id] = s
    if len(groups) < 2 or any(g.keys() != index.keys() for g in groups.values()):
        raise ValueError(
            "Need a complete score grid for at least two readers, including missing rows"
        )
    return groups


def report(cases: Sequence[Case], scores: Sequence[Observation], skip: set[str]) -> str:
    groups = group_scores(cases, scores)
    index = {c.id: c for c in cases}
    if skip - index.keys():
        raise ValueError("Unknown excluded case")
    eligible = [c for c in cases if c.id not in skip]
    shared = [c for c in eligible if all(g[c.id].status is not None for g in groups.values())]
    positive = [c.id for c in shared if c.expect == "ok"]
    negative = [c.id for c in shared if c.expect != "ok"]
    if not positive:
        raise ValueError("No shared expected-readable cases")
    lines = [
        "# Matched reader benchmark",
        "",
        f"{len(eligible)} eligible cases, {len(shared)} shared attempts, "
        f"{len(positive)} expected reads and {len(negative)} expected alternative outcomes in the shared set.",
        "",
    ]
    if skip:
        lines += ["Excluded by request: " + ", ".join(sorted(skip)), ""]
    lines += [
        "## Archive coverage",
        "",
        *header(
            "Reader", "Observed / eligible", "Missing expected reads", "Missing other outcomes"
        ),
    ]
    for name, group in groups.items():
        absent = [c for c in eligible if group[c.id].status is None]
        lines.append(
            line(
                name,
                f"{len(eligible) - len(absent)}/{len(eligible)}",
                ", ".join(c.id for c in absent if c.expect == "ok") or "—",
                ", ".join(c.id for c in absent if c.expect != "ok") or "—",
            )
        )
    lines += extraction_tables(groups, positive, eligible)
    lines += category_table(groups, positive, index)
    if negative:
        lines += [
            "",
            "## Expected alternative outcomes",
            "",
            "Exact matches include the expected block subtype when specified. API wrappers differ in the detail they preserve.",
            "",
            *header(
                "Reader",
                "Label alone",
                "Label and subtype",
                "Nonempty output",
                "Label and subtype / all observed alternatives",
            ),
        ]
        for name, group in groups.items():
            observed = [
                group[c.id] for c in eligible if c.expect != "ok" and group[c.id].status is not None
            ]
            lines.append(
                line(
                    name,
                    f"{sum(group[i].status == index[i].expect for i in negative)}/{len(negative)}",
                    f"{sum(bool(group[i].exact_status) for i in negative)}/{len(negative)}",
                    f"{sum(bool(group[i].returned) for i in negative)}/{len(negative)}",
                    f"{sum(bool(r.exact_status) for r in observed)}/{len(observed)}",
                )
            )
    lines += timing_table(groups, positive)
    return "\n".join(lines) + "\n"


def extraction_tables(groups: Groups, positive: list[str], eligible: list[Case]) -> list[str]:
    lines = [
        "",
        "## Extraction on shared expected reads",
        "",
        "Percentages are means across pages with that check. Parentheses give the number of pages scored.",
        "",
        *header(
            "Reader",
            "Nonempty",
            "All passages and OK status",
            "Full pass",
            "Passage recall",
            "Structure retained",
            "Unwanted text ↓",
        ),
    ]
    for name, group in groups.items():
        rows = [group[i] for i in positive]
        lines.append(
            line(
                name,
                f"{sum(bool(r.returned) for r in rows)}/{len(rows)}",
                f"{sum(r.status == 'ok' and r.recall == 1 for r in rows)}/{len(rows)}",
                f"{sum(bool(r.full_pass) for r in rows)}/{len(rows)}",
                pct(r.recall for r in rows),
                pct(r.structure for r in rows),
                pct(r.noise for r in rows),
            )
        )
    lines += [
        "",
        "## Full passes on all eligible expected reads",
        "",
        "Bounds treat every absent capture as a failure at the low end and a full pass at the high end.",
        "",
        *header(
            "Reader", "Observed full passes", "Missing", "Possible full passes / eligible reads"
        ),
    ]
    for name, group in groups.items():
        rows = [group[c.id] for c in eligible if c.expect == "ok"]
        passed = sum(bool(r.full_pass) for r in rows)
        missing = sum(r.status is None for r in rows)
        lines.append(line(name, passed, missing, f"{passed} to {passed + missing} / {len(rows)}"))
    ref = next(iter(groups))
    lines += [
        "",
        "## Paired full passes on all expected reads observed by each pair",
        "",
        *header(
            "Reader pair", "First alone passed", "Both passed", "Both failed", "Second alone passed"
        ),
    ]
    for name, group in groups.items():
        if name != ref:
            pairs = [
                (groups[ref][c.id].full_pass, group[c.id].full_pass)
                for c in eligible
                if c.expect == "ok"
                and groups[ref][c.id].status is not None
                and group[c.id].status is not None
            ]
            lines.append(
                line(
                    f"{ref} / {name}",
                    *(
                        pairs.count(p)
                        for p in [(True, False), (True, True), (False, False), (False, True)]
                    ),
                )
            )
    return lines


def category_table(groups: Groups, positive: list[str], index: dict[str, Case]) -> list[str]:
    lines = [
        "",
        "## Full passes by page type",
        "",
        *header("Page type", "Shared expected reads", *groups),
    ]
    for category in sorted({index[i].category for i in positive}):
        ids = [i for i in positive if index[i].category == category]
        lines.append(
            line(
                category,
                len(ids),
                *(sum(bool(g[i].full_pass) for i in ids) for g in groups.values()),
            )
        )
    return lines


def timing_table(groups: Groups, positive: list[str]) -> list[str]:
    lines = [
        "",
        "## Recorded request duration",
        "",
        "Only shared expected reads timed by every reader enter this table. Recorded failures are included. Client boundaries and capture dates differ. Archive cache states were uncontrolled.",
        "",
        *header(
            "Reader",
            "Timed cases",
            "Empty outputs",
            "Median ms",
            "p90 ms (nearest rank)",
            "All readers passed (n)",
            "Median ms on shared passes",
        ),
    ]
    timed = [i for i in positive if all(g[i].ms is not None for g in groups.values())]
    clean = [i for i in timed if all(g[i].full_pass for g in groups.values())]
    for name, group in groups.items():
        clean_times = [t for i in clean if (t := group[i].ms) is not None]
        durations = sorted(t for i in timed if (t := group[i].ms) is not None)
        lines.append(
            line(
                name,
                len(durations),
                sum(not group[i].returned for i in timed),
                f"{median(durations):g}" if durations else "—",
                durations[ceil(0.9 * len(durations)) - 1] if durations else "—",
                len(clean_times),
                f"{median(clean_times):g}" if clean_times else "—",
            )
        )
    return lines


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases-dir", type=Path, default=Path("evals/cases"))
    commands = parser.add_subparsers(dest="command", required=True)
    capture = commands.add_parser(
        "score", help="rescore archived Markdown and request metadata to CSV"
    )
    capture.add_argument("--reader", action="append", required=True, metavar="NAME=DIR")
    capture.add_argument("--out", type=Path, required=True)
    replay = commands.add_parser("report", help="print a paired report from the score CSV")
    replay.add_argument("scores", type=Path)
    replay.add_argument("--exclude", action="append", default=[], metavar="CASE_ID")
    args = parser.parse_args()
    cases = load_cases(args.cases_dir)
    if args.command == "report":
        with args.scores.open(newline="") as stream:
            print(report(cases, read_scores(stream), set(args.exclude)), end="")
        return
    all_scores: list[Observation] = []
    names: set[str] = set()
    for entry in args.reader:
        name, sep, raw = entry.partition("=")
        directory = Path(raw)
        if not sep or not raw or not directory.is_dir() or name in names:
            parser.error(f"Expected a unique NAME=DIR pointing to an existing directory: {entry}")
        names.add(name)
        rows = [observe(c, name, directory) for c in cases]
        if not any(row.status is not None for row in rows):
            parser.error(f"No captures found for {name}")
        all_scores.extend(rows)
    report(cases, all_scores, set())
    with args.out.open("w", newline="") as stream:
        write_scores(stream, all_scores)


if __name__ == "__main__":
    main()
