"""Draw frozen task slots. Reject and refill without changing the stratum or seed."""

import argparse
import hashlib
import json
import random
import re
from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from datetime import datetime
from functools import partial
from itertools import islice
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit

from evals.capability import slots_b3, video_b3
from evals.capability.authors import prepare as write_task
from evals.capability.capture_bench import capture_page
from evals.capability.capture_manual import UNAVAILABLE
from evals.capability.design_b3 import (
    B3,
    B3_FIRST,
    B3_PILOT,
    B3_PILOT_SEED,
    DATA_RESERVES,
    OSTI_LONG,
    OSTI_ORIGINAL,
    R2_NEXT,
    R8_RESERVE,
    W1_SECOND,
    W3_RESERVE,
    tier_for,
)
from evals.capability.draw_pauses import B3_PAUSES, B3_SPAN, DownloadPauses
from evals.capability.find_b3 import bind_name, document_name, name_is_unique
from evals.capability.network import CatalogueUnusable, DownloadFailed, PoolError, Reject
from evals.capability.overlap import key
from evals.capability.pools import LiveSource
from evals.capability.pools_index import Candidate
from evals.capability.tasks import VERY_HARD, Tier, read_jsonl
from evals.neutral.sample import external, write_private

type Data = dict[str, Any]
type Prepare = Callable[[str, int, str, Data, random.Random], Data]
type Plan = Mapping[str, tuple[str, ...]]
FULL = {
    "A1": ("docs",) * 50,
    "A2": ("shared",) * 50,
    "B1": ("js",) * 10,
    "B2": ("arxiv", "nist", "osti", "scotus", "rfc-pdf") * 2,
    "B3": ("csv", "xlsx") * 5,
    "B4": ("rfc", "w3c", "man7") * 3 + ("rfc",),
    "B5": ("docs",) * 10,
    "B6": ("pypi", "github") * 5,
    "B7": ("video",) * 10,
    "C1": ("docs",) * 10,
    "C2": ("mixed",) * 10,
}
PILOT = {row: seq[: 2 if row == "A1" else 1] for row, seq in FULL.items()}

# Benchmark 1's B4 frames, which stand in for each other when one runs out.
B4_FRAMES = ("rfc", "w3c", "man7")
# Benchmark 2 takes hard pages only. A hard stratum is named after its row, so its streams are
# the ones benchmark 1's row of that name would draw; its very hard stratum follows it, so the
# draw's duplicate check keeps a page shared by both in the hard stratum. Hard rows mix benchmark
# 1's families three times over, with two exceptions. B7 reads two years of stories instead of
# one. B4 reads Wikipedia's longest articles: benchmark 1's B4 frames held about 43 pages of
# 200,000 or more visible characters in about 11,000, and benchmark 1 used 10 of them.
_HARD = {
    "B1": ("js",) * 30,
    "B2": ("arxiv", "nist", "osti", "scotus", "rfc-pdf") * 6,
    "B3": ("csv", "xlsx") * 15,
    "B4": ("wikipedia",) * 30,
    "B5": ("docs",) * 30,
    "B6": ("pypi", "github") * 15,
    "B7": ("video-730",) * 30,
}
# Very hard families are those whose documents can reach the dials in qualify_extreme.py. No
# arXiv PDF in benchmark 1's cache reached 200 pages; the B2 dial is now 100 pages.
_VERY_HARD = {
    "B1": ("js",) * 30,
    "B2": ("nist", "osti", "scotus") * 10,
    "B3": ("csv", "xlsx") * 15,
    "B4": ("wikipedia",) * 30,
    "B5": ("docs",) * 30,
    "B6": ("pypi", "github") * 15,
    "B7": ("video-long",) * 30,
}
HARD = {
    name: families
    for row in _HARD
    for name, families in ((row, _HARD[row]), (f"{row} {VERY_HARD}", _VERY_HARD[row]))
}
# One slot per stratum; the very hard slot takes the row's second family where it has one, so
# the pilot reaches every new qualification path (XLSX sheets, GitHub windows, OSTI PDFs).
HARD_PILOT = {
    name: (families[0],) if name in _HARD else (families[min(1, len(families) - 1)],)
    for name, families in HARD.items()
}
HARD_PILOT_SEED = "pilot-hard"


class Source(Protocol):
    def stream(self, family: str, rng: random.Random) -> Iterator[Candidate]: ...
    def check(self, url: str) -> None: ...
    def capture(
        self, row: str, n: int, c: Candidate, rng: random.Random, *, tier: Tier | None = None
    ) -> tuple[str, Data]: ...
    def kept(self, task: Data) -> None: ...


def stratum(name: str) -> tuple[str, Tier | None]:
    """A plan key is a row ("B2") or a row and its tier ("B2 very hard")."""
    row, _, tier = name.partition(" ")
    if not tier:
        return row, None
    if tier != VERY_HARD:
        raise ValueError(f"unknown stratum {name!r}")
    return row, VERY_HARD


def plan_for(seed: str, design: str, *, block_a_80: bool) -> Plan:
    pilots = {"pilot": "full", HARD_PILOT_SEED: "hard", B3_PILOT_SEED: "b3"}
    if seed in pilots and pilots[seed] != design:
        raise ValueError(f"seed {seed} pilots the {pilots[seed]} design")
    if design == "hard":
        if block_a_80:
            raise ValueError("the Block A cut belongs to the full design")
        return HARD_PILOT if seed == HARD_PILOT_SEED else HARD
    if design == "b3-first":
        if block_a_80 or seed in pilots:
            raise ValueError("the first scored benchmark 3 plan takes a fresh seed and no cut")
        return B3_FIRST
    if design == "b3":
        if block_a_80:
            raise ValueError("the Block A cut belongs to the full design")
        return B3_PILOT if seed == B3_PILOT_SEED else B3
    if seed == "pilot":
        return PILOT
    return {k: v[:40] if block_a_80 and k.startswith("A") else v for k, v in FULL.items()}


def rows_of(plan: Plan, rows: str, design: str) -> Plan:
    """The plan cut to some of its rows, in plan order. Benchmark 3 only."""
    if design != "b3":
        raise ValueError("--rows draws part of the benchmark 3 plan only")
    wanted = {row.strip() for row in rows.split(",") if row.strip()}
    unknown = wanted - set(plan)
    if not wanted or unknown:
        raise ValueError(f"unknown rows: {', '.join(sorted(unknown)) or 'none given'}")
    return {row: frames for row, frames in plan.items() if row in wanted}


def prior_pages(paths: list[Path]) -> frozenset[bytes]:
    """The task pages of earlier benchmarks; a later benchmark never draws them again."""
    urls = [record["url"] for path in paths for record in read_jsonl(path)]
    if not all(isinstance(url, str) and url for url in urls):
        raise ValueError("a prior task file has a task without a URL")
    return frozenset(key(url) for url in urls)


# Full rows whose failed index lookup pauses the draw, like full R4's catalogue (2026-12-13).
INDEX_PAUSE_ROWS = frozenset({"R2", "R6", "T1"})


def _other_format(family: str) -> str:
    """The other data format, in the same catalogue: data.gov.au's or the reserve's."""
    other = {"csv": "xlsx", "xlsx": "csv"}
    reserves = {DATA_RESERVES[a]: DATA_RESERVES[b] for a, b in other.items()}
    return (other | reserves)[family]


def _attempt_cap(row: str) -> int:
    """Benchmark 3 stops a row that cannot fill. Earlier draws keep the long cap."""
    if row == "W2":
        # Visitor checks are rare: about 1 in 40 candidates in the pilot, none in the first
        # 45 shared pages of the first scored draw (2026-12-12). 200 would stop the draw.
        return 400
    if row[:1] in {"R", "T", "W"}:
        return 200
    return 1_000_000


def _rng(seed: str, *parts: object) -> random.Random:
    digest = hashlib.sha256(json.dumps([seed, *parts]).encode()).digest()
    return random.Random(digest)  # noqa: S311 - reproducible public draws


def _prepare(
    source: Source, prepare: Prepare, seed: str, name: str, event: Data, url: str, evidence: Data
) -> Data:
    row, n, attempt = event["row"], event["ordinal"], event["attempt"]
    try:
        return prepare(row, n, url, evidence, _rng(seed, name, n, attempt, "author"))
    except Reject as exc:
        if not (
            str(exc) == "no checkable fact" and row in {"A1", "A2"} and evidence.get("_suppressed")
        ):
            raise
        review = getattr(source, "review_questionless", None)
        if review is None:
            raise PoolError("missing ordinary-browser review facility") from exc
        manual = review(url, _rng(seed, name, n, attempt, "manual"))
        return prepare(row, n, url, manual, _rng(seed, name, n, attempt, "author"))


def draw(  # noqa: PLR0912, PLR0913, PLR0915
    seed: str,
    plan: Plan,
    source: Source,
    prepare: Prepare,
    log: Callable[[Data], None],
    *,
    restored: list[Data] | None = None,
    kept_only: bool = False,
    pauses: DownloadPauses | None = None,
    excluded: frozenset[bytes] = frozenset(),
    slots: slots_b3.Slice | None = None,
) -> list[Data]:
    """A journal can resume an interrupted draw with previously checked tasks and rejections.

    With `kept_only`, replay just those records, even if the last slot ended in rejection.
    The caller supplies a cache-only source so replay cannot fetch missing indexes.

    `pauses` records each pause for a candidate's own failed download and rejects a candidate
    whose download keeps failing (draw_pauses.py); without it every such failure pauses.
    `excluded` holds the page keys of earlier benchmarks' tasks (prior_pages).

    A plan key names a stratum (stratum). Its seeded streams are keyed by that name and its
    ordinals continue the row's, so a row's very hard tasks follow its hard ones. A key that is
    only a row draws exactly as before strata existed.

    `slots` (1-based, inclusive) draws only those ordinals of each row; every other slot is
    skipped before its stream is opened (slots_b3.py).
    """
    streams: dict[tuple[str, str], Iterator[Candidate]] = {}

    history = restored or []
    # Full T1 closes its original OSTI order after the OSTI candidates its journal already
    # holds. Afterwards T1 journals no "osti" event, so every later resume counts the same.
    t1_osti = sum(1 for e in history if e.get("row") == "T1" and e.get("pool") == "osti")

    def journaled(row: str, pool: str) -> int:
        return sum(1 for e in history if e.get("row") == row and e.get("pool") == pool)

    # Full R4's and T1's data formats whose data.gov.au order has given way to the reserve.
    # Once the journal holds a reserve event, the original order ends after its journaled
    # candidates, so replay and every resume switch at the same attempt (PROTOCOL-3).
    switched = {
        (row, fmt)
        for row in ("R4", "T1")
        for fmt, reserve in DATA_RESERVES.items()
        if journaled(row, reserve)
    }

    def stream(name: str, family: str) -> Iterator[Candidate]:
        if (name, family) not in streams:
            found = source.stream(family, _rng(seed, name, family, "pool"))
            row = stratum(name)[0]
            if family == "osti" and plan[name] == B3.get(row):
                # Full R2 and T1 close the original OSTI order after their journaled candidates.
                if row == "R2":
                    found = islice(found, OSTI_ORIGINAL)
                elif row == "T1":
                    found = islice(found, t1_osti)
            if (row, family) in switched and plan[name] == B3.get(row):
                found = islice(found, journaled(row, family))
            streams[name, family] = found
        return streams[name, family]

    def drawn(name: str, family: str, data_slot: bool) -> Candidate | None:
        """The next candidate. An unusable data.gov.au frame ends its order in a data slot."""
        try:
            return next(stream(name, family), None)
        except CatalogueUnusable:
            if not data_slot or family not in DATA_RESERVES:
                raise
            switched.add((stratum(name)[0], family))
            streams[name, family] = iter(())
            return None

    def reserved(row: str, family: str) -> str | None:
        return DATA_RESERVES[family] if (row, family) in switched else None

    cursor = 0
    seen: set[bytes] = set()
    hosts: set[str | None] = set()
    taken: Counter[str] = Counter()
    result: list[Data] = []
    for name, families in plan.items():
        row, tier = stratum(name)
        full_r4 = row == "R4" and families == B3["R4"]
        full_r8 = row == "R8" and families == B3["R8"]
        full_w3 = row == "W3" and families == B3["W3"]
        full_w1 = row == "W1" and families == B3["W1"]
        full_r2 = row == "R2" and families == B3["R2"]
        full_t1 = row == "T1" and families == B3["T1"]
        index_pause = full_r4 or (row in INDEX_PAUSE_ROWS and families == B3[row])
        first = taken[row] + 1
        taken[row] += len(families)
        for n, primary in enumerate(families, first):
            if not slots_b3.within(slots, n):
                continue
            # Full T1's slots take the supply rules of the full row whose frame they draw:
            # R2 for PDFs, R4 for data files, R8 for videos (PROTOCOL-3).
            data_slot = full_r4 or (full_t1 and primary in {"csv", "xlsx"})
            pdf_slot = full_r2 or (full_t1 and primary in {"nist-sp", "osti", "scotus"})
            video_reserve = full_r8 or (full_t1 and primary == "video-long")
            fallback = (
                [f for f in B4_FRAMES if f != primary]
                if row == "B4" and primary in B4_FRAMES
                else []
            )
            queue = iter([primary, *fallback])
            family = next(queue)
            cap = _attempt_cap(row)
            csv_slot = full_r4 and primary == "csv"
            limit = 2 * cap if csv_slot else cap
            attempt = 0
            # Full R8 stops at the end of its two finite lists, even across slot boundaries.
            while True:
                # Even opening the next pool may need a new index. Stop before touching it.
                if kept_only and cursor == len(history):
                    return result
                if not full_r8 and attempt >= limit:
                    raise PoolError(f"{row} attempt limit exceeded")
                attempt += 1
                if csv_slot and attempt == cap + 1:
                    family = DATA_RESERVES["xlsx"] if family == DATA_RESERVES["csv"] else "xlsx"
                event: Data = {"row": row, "ordinal": n, "attempt": attempt, "pool": family}
                if tier:
                    event["tier"] = tier
                try:
                    candidate = drawn(name, family, data_slot)
                    if candidate is None and data_slot and reserved(row, family):
                        # data.gov.au's frame is unusable: continue from the frozen reserve.
                        # The switch consumes no attempt (PROTOCOL-3, 2026-12-13).
                        family = reserved(row, family) or family
                        event["pool"] = family
                        candidate = drawn(name, family, data_slot)
                    if candidate is None and data_slot:
                        # No file, no attempt. Allow up to 200 from the surviving order
                        # without going past the existing 400-attempt ceiling (PROTOCOL-3).
                        family = _other_format(family)
                        event["pool"] = family
                        limit = min(attempt - 1 + cap, 2 * cap)
                        candidate = drawn(name, family, data_slot)
                        if candidate is None and reserved(row, family):
                            family = reserved(row, family) or family
                            event["pool"] = family
                            candidate = drawn(name, family, data_slot)
                    elif candidate is None and video_reserve and family == primary:
                        # Switching lists consumes no attempt. Replay sees the actual family.
                        family = R8_RESERVE
                        event["pool"] = family
                        candidate = next(stream(name, family), None)
                    elif candidate is None and full_w3 and family == "walled":
                        # Same rule for W3's walled half: the reserve opens only after the
                        # original list ends, and the attempt keeps its number.
                        family = W3_RESERVE
                        event["pool"] = family
                        candidate = next(stream(name, family), None)
                    elif candidate is None and full_w1 and family == "shop":
                        # Full W1 walks the retailer sheet a second time once the first pass
                        # ends (PROTOCOL-3). The attempt keeps its number.
                        family = W1_SECOND
                        event["pool"] = family
                        candidate = next(stream(name, family), None)
                    elif candidate is None and pdf_slot and family in R2_NEXT:
                        # Full R2 continues an ended list from its reserve, and a Supreme Court
                        # reserve that ends from the OSTI one. The attempt keeps its number.
                        while candidate is None and family in R2_NEXT:
                            family = R2_NEXT[family]
                            event["pool"] = family
                            candidate = next(stream(name, family), None)
                except Reject as cause:
                    if index_pause:
                        # A failed index lookup closes the generator before it yields a
                        # candidate. Logging a rejection here would consume a real candidate
                        # and duplicate the attempt on replay (PROTOCOL-3, 2026-12-13).
                        raise PoolError(
                            f"{row} {family} catalogue failed: {cause}; retry with the same seed"
                        ) from cause
                    # A refusal while the stream is still producing candidates is that
                    # candidate's rejection. It must not abort the draw.
                    rejection = event | {"decision": "rejected", "reason": str(cause)}
                    if kept_only:
                        if history[cursor] != rejection:
                            raise ValueError(
                                "draw journal disagrees with the replayed pool"
                            ) from cause
                        cursor += 1
                    else:
                        log(rejection)
                    streams[name, family] = iter(())
                    continue
                if candidate is None:
                    replacement = next(queue, None)
                    if replacement is None:
                        raise PoolError(f"{row} {primary} exhausted before task {n}")
                    family = replacement
                    continue
                if candidate.shop_pass:
                    # Only W1's later passes set it; earlier events have no such field.
                    event["shop_pass"] = candidate.shop_pass
                if (data_slot and family not in {primary, DATA_RESERVES.get(primary)}) or (
                    pdf_slot and primary == "scotus" and family == OSTI_LONG
                ):
                    event["shortfall_from"] = primary
                if cursor < len(history):
                    prior = history[cursor]
                    cursor += 1
                    if prior.get("tier") != tier or any(
                        prior[k] != value for k, value in event.items()
                    ):
                        raise ValueError("draw journal disagrees with the replayed pool")
                    task = prior.get("task")
                    if task is None:
                        continue
                    if row == "W1":
                        # LiveSource also saves a recipe on a fresh keep. Replay only the count.
                        getattr(source, "count_kept", source.kept)(task)
                else:
                    try:
                        if row == "B1":
                            event["frame"] = (
                                "Tranco" if candidate.kind == "tranco" else "package/shared"
                            )
                        source.check(candidate.url)
                        event["source_url"] = candidate.url
                        rng = _rng(seed, name, n, attempt, "capture")
                        chosen = tier_for(row, tier)
                        if row == "W3" and family == "missing":
                            candidate = Candidate(
                                candidate.url, candidate.kind, candidate.label, "missing"
                            )
                        try:
                            url, evidence = (
                                source.capture(row, n, candidate, rng, tier=chosen)
                                if chosen
                                else source.capture(row, n, candidate, rng)
                            )
                        except DownloadFailed as failure:
                            if pauses is None or not pauses.exhausted(event, str(failure)):
                                raise
                            raise Reject(pauses.reason) from failure
                        for field in ("plain_status", "github_homepage_fallback"):
                            if field in evidence:
                                event[field] = evidence[field]
                        source.check(url)
                        event["url"] = url
                        if key(url) in excluded:
                            raise Reject("page used by a prior benchmark")
                        if key(url) in seen:
                            raise Reject("duplicate draw")
                        if (
                            row in {"C2", "W3"}
                            and family in {"mixed", "missing"}
                            and (urlsplit(url).hostname in hosts)
                        ):
                            raise Reject("duplicate control host")
                        if row == "T1":
                            evidence = bind_name(evidence, candidate)
                            named = document_name(evidence, candidate)
                            names = getattr(source, "frame_names", None)
                            # Leave out the candidate's own index record. A NIST record's
                            # captured URL is its linked PDF, not the record (PROTOCOL-3).
                            frame = list(names(candidate.url)) if names is not None else []
                            if not name_is_unique(named, frame):
                                raise Reject("document name is not unique")
                        event["qualified"] = True
                        task = _prepare(source, prepare, seed, name, event, url, evidence)
                        source.kept(task)
                    except Reject as cause:
                        if cause.plain_status is not None:
                            event["plain_status"] = cause.plain_status
                        if str(cause) in {
                            "machine policy",
                            "overlap",
                            "ineligible address",
                            "nonpublic address",
                        }:
                            event.pop("source_url", None)
                            event.pop("url", None)
                        log(event | {"decision": "rejected", "reason": str(cause)})
                        continue
                    log(
                        event
                        | {"decision": "kept", "reason": "verified and screened", "task": task}
                    )
                seen.add(key(task["url"]))
                if row == "C2" or (row == "W3" and family == "missing"):
                    hosts.add(urlsplit(task["url"]).hostname)
                result.append(task)
                break
    if cursor < len(history):
        raise ValueError("draw journal has extra records")
    return result


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--seed",
        required=True,
        help=f"pilot, {HARD_PILOT_SEED}, {B3_PILOT_SEED} or the last 16 block-hash digits",
    )
    p.add_argument(
        "--as-of", required=True, help="ISO 8601 block time or pilot draw time with UTC offset"
    )
    p.add_argument("--private", type=Path, required=True, help="private replay and capture folder")
    p.add_argument("--out", type=Path, required=True, help="task and draw log directory")
    p.add_argument(
        "--kept-only",
        action="store_true",
        help="replay cached pools and export the journal so far without advancing the draw",
    )
    p.add_argument(
        "--fetch-indexes",
        action="store_true",
        help="with --kept-only on a copied capture folder, fetch public index replies it lacks",
    )
    p.add_argument(
        "--runtime", type=Path, required=True, help="clean no-tool author runtime config"
    )
    p.add_argument("--private-evals", type=Path)
    p.add_argument(
        "--no-manual",
        action="store_true",
        help="log and reject candidates that need a new manual observation",
    )
    p.add_argument("--block-a-80", action="store_true", help="predeclared size cut before scoring")
    p.add_argument(
        "--design",
        choices=["full", "hard", "b3", "b3-first"],
        default="full",
        help="full: benchmark 1; hard: benchmark 2; b3: benchmark 3; b3-first: first scored plan",
    )
    p.add_argument(
        "--rows",
        help="b3 only: draw these rows of the plan (comma-separated), e.g. R2,R3. Each row's "
        "stream depends only on the seed and the row, so rows drawn apart pick the same pages "
        "a single draw would, except that a page can then repeat across draws",
    )
    p.add_argument(
        "--slots",
        metavar="FIRST-LAST",
        help="b3 with one --rows row: draw only these 1-based slots, e.g. 9-16. Other slots "
        "open no stream. A slice must hold every slot of each family it draws",
    )
    p.add_argument(
        "--exclude-tasks",
        type=Path,
        action="append",
        default=[],
        help="a prior benchmark's tasks.jsonl whose pages this draw never takes (repeatable)",
    )
    return p


# The per-retailer cap the first scored draw used before 2026-12-12 4:15 PM PT.
B3_FIRST_TRIES = 47


def first_cycle_urls(events: list[Data]) -> list[str]:
    """Pages W1's first cycle drew. The list grows while the draw runs; the second cycle reads
    it when it opens, after the first cycle's last event."""
    return [
        str(event[field])
        for event in events
        if event.get("row") == "W1" and event.get("pool") == "shop"
        for field in ("source_url", "url")
        if event.get(field)
    ]


def first_cycle_kept_urls(events: list[Data]) -> list[str]:
    """Pages of W1's first-cycle keeps. W1's later passes revisit their retailers."""
    return [
        str(event[field])
        for event in events
        if event.get("row") == "W1"
        and event.get("pool") == "shop"
        and event.get("decision") == "kept"
        for field in ("source_url", "url")
        if event.get(field)
    ]


def journaled_retailers(prior: list[Data], cap: int) -> dict[str, int]:
    """Hosts with a journaled W1 candidate, without "www.", each mapped to cap."""
    hosts = {
        (urlsplit(str(event.get("source_url") or "")).hostname or "").removeprefix("www.")
        for event in prior
        if event.get("row") == "W1"
    }
    return {host: cap for host in sorted(hosts) if host}


def _open_source(args: argparse.Namespace, private: Path, instant: datetime) -> LiveSource:
    source = LiveSource.open(
        private,
        instant,
        private_evals=args.private_evals,
        no_manual=args.no_manual,
        cache_only=getattr(args, "kept_only", False) and not getattr(args, "fetch_indexes", False),
    )
    source.r8_duration_first = args.design == "b3" and args.seed != B3_PILOT_SEED
    if args.design in {"b3", "b3-first"}:
        # Shop and refusing pages are read from the capbench window, not from the driven browser.
        source.page_view = capture_page
        # The gold window observes the rendered pages a person would otherwise be asked to.
        source.gold_observes = True
        # R1's fact must be JavaScript-only, not its whole page (PROTOCOL-3, R1).
        source.js_block_rule = True
        # W2 skips the Chromium render for a page plain HTTP already reads (PROTOCOL-3, W2).
        source.w2_plain_first = True
    if args.design in {"b3", "b3-first"}:
        source.translated_429_rejects = True
        # A failed transfer while the internet answers rejects the candidate (PROTOCOL-3, draw).
        source.net.online_failure_rejects = True
        # The first scored draw's second retailer showed no specification row on any of 47
        # pages (2026-12-12), and four more retailers did the same. A retailer gets 12 tries.
        # In the first set, retailers the journal already tried keep the 47 they were drawn under.
        source.shop_tries_per_retailer = 12
    if args.design == "b3-first":
        # Six shop questions come from six retailers, not two.
        source.shop_per_retailer = 1
    return source


def main() -> None:
    p = _parser()
    args = p.parse_args()
    pilots = {"pilot", HARD_PILOT_SEED, B3_PILOT_SEED}
    if args.seed not in pilots and not re.fullmatch("[0-9a-f]{16}", args.seed):
        p.error("invalid seed")
    # A block hash begins with zeroes at current difficulty; its last digits carry the entropy.
    if args.seed == "0" * 16:
        p.error("an all-zero seed is the start of a block hash; use its last 16 digits")
    instant = datetime.fromisoformat(args.as_of)
    if instant.tzinfo is None:
        p.error("as-of needs a UTC offset")
    if args.seed in pilots and args.block_a_80:
        p.error("pilot size is fixed")
    private = external(args.private)
    if args.kept_only and any(
        path.resolve().is_relative_to(private)
        for path in (args.out, args.out / "tasks.jsonl", args.out / "draw.jsonl")
    ):
        p.error("--kept-only needs --out outside the private directory")
    if (private / "trial.json").exists():
        p.error("use a separate private directory for the task draw")
    try:
        plan = plan_for(args.seed, args.design, block_a_80=args.block_a_80)
        if args.rows:
            plan = rows_of(plan, args.rows, args.design)
        slots = _slice(plan, args.slots)
    except ValueError as error:
        p.error(str(error))
    excluded = prior_pages(args.exclude_tasks)

    source = _open_source(args, private, instant)
    meta: Data = {"seed": args.seed, "time": instant.isoformat(), "plan": plan}
    # Only a hard draw or an exclusion adds keys, so a benchmark 1 manifest is unchanged.
    if args.design != "full":
        meta["design"] = args.design
    if args.exclude_tasks:
        meta["excluded_tasks"] = sorted(
            hashlib.sha256(path.read_bytes()).hexdigest() for path in args.exclude_tasks
        )
    manifest = private / "draw.json"
    journal = private / "draw-journal.jsonl"
    prior = (
        [json.loads(line) for line in journal.read_bytes().splitlines()] if journal.exists() else []
    )
    _write_manifest(manifest, meta, slots, prior, write=not args.kept_only)

    if args.design == "b3-first":
        source.shop_tries_by_host = journaled_retailers(prior, B3_FIRST_TRIES)
    if args.design == "b3" and args.seed != B3_PILOT_SEED:
        # Full W1 leaves a retailer that gave nothing in 3 tries (PROTOCOL-3, 2026-12-13).
        source.shop_early_leave = 3
        source.shop_early_after = sum(1 for event in prior if event.get("row") == "W1")
        # Its second cycle skips every product URL the first cycle drew (PROTOCOL-3).
        source.shop_used = partial(first_cycle_urls, prior)
        # Its later passes revisit only retailers with a keep (PROTOCOL-3, 2026-12-13).
        source.shop_first_kept = partial(first_cycle_kept_urls, prior)

    def record(event: Data) -> None:
        prior.append(event)
        write_private(journal, b"".join(json.dumps(e).encode() + b"\n" for e in prior))

    tasks = draw(
        args.seed,
        plan,
        source,
        partial(write_task, runtime=args.runtime, headings=source.headings),
        record,
        restored=prior.copy(),
        kept_only=args.kept_only,
        pauses=(
            DownloadPauses(private / "draw-pauses.jsonl", least=B3_PAUSES, span=B3_SPAN)
            if args.design in {"b3", "b3-first"}
            else DownloadPauses(private / "draw-pauses.jsonl")
        ),
        excluded=excluded,
        slots=slots,
    )
    _publish(args, tasks, prior, plan, source)


def _slice(plan: Plan, text: str | None) -> slots_b3.Slice | None:
    """The --slots slice, for a b3 draw of one row only."""
    if text is None:
        return None
    if len(plan) != 1:
        raise ValueError("--slots needs --rows naming exactly one row")
    ((name, families),) = plan.items()
    chosen = slots_b3.parse(text)
    slots_b3.check(name, families, chosen)
    return chosen


def _write_manifest(
    manifest: Path, meta: Data, slots: slots_b3.Slice | None, prior: list[Data], *, write: bool
) -> None:
    """A new part records its slice. A part begun without one may resume as a slice.

    Its manifest stays as written, and every journaled event must lie inside the slice.
    """
    plain = json.dumps(meta, sort_keys=True).encode()
    content = json.dumps(meta | {"slots": list(slots)}, sort_keys=True).encode() if slots else plain
    if manifest.exists():
        found = manifest.read_bytes()
        if found == content:
            return
        if slots and found == plain:
            if any(not slots_b3.within(slots, event["ordinal"]) for event in prior):
                raise ValueError("the draw journal has slots outside --slots")
            return
        raise ValueError("use a separate private directory for each draw")
    if write:
        write_private(manifest, content)


def _publish(
    args: argparse.Namespace,
    tasks: list[Data],
    prior: list[Data],
    plan: Plan,
    source: Source,
) -> None:
    args.out.mkdir(parents=True, exist_ok=True)
    entries = [{k: v for k, v in e.items() if k != "task"} for e in prior]
    for fname, records in (("tasks.jsonl", tasks), ("draw.jsonl", entries)):
        path = args.out / fname
        payload = "".join(json.dumps(t, ensure_ascii=False) + "\n" for t in records)
        if path.exists() and path.read_text() != payload:
            raise ValueError("existing public output differs; choose a new output directory")
        path.write_text(payload)
    unavailable = Counter(
        e["row"] + (f" {e['tier']}" if e.get("tier") else "")
        for e in entries
        if e["decision"] == "rejected" and e["reason"].startswith(UNAVAILABLE)
    )
    summary: Data = {
        "kept": len(tasks),
        "a1_github_homepage_fallback_kept": sum(
            1
            for e in entries
            if e["row"] == "A1" and e["decision"] == "kept" and e.get("github_homepage_fallback")
        ),
        "rejections": dict(Counter(e["reason"] for e in entries if e["decision"] == "rejected")),
    }
    if args.no_manual or unavailable:
        summary["manual_unavailable_by_row"] = {name: unavailable[name] for name in plan}
    if plan.get("R8") == B3["R8"]:
        summary["r8_by_pool"] = video_b3.counts(entries)
    report = getattr(source, "shop_report", None)
    if report:
        summary["shop_strata"] = dict(report)
    freeze = getattr(source, "freeze", None)
    if freeze is not None and freeze.record():
        summary["inputs"] = freeze.record()
    print(json.dumps(summary, sort_keys=True))


if __name__ == "__main__":
    main()
