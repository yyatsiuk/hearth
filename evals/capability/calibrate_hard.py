"""Measure a private draw or trial folder against the very hard dials. Read-only.

Prints counts and distributions only: no URL, title, sheet name, file name or page text leaves
the folder. Run it with the draw's own command line (`uv run --with pandas==3.1.2 --with
pdfplumber==0.11.10 python -m evals.capability.calibrate_hard "$BENCH/pilot-draw"`); without
pdfplumber the PDF section says so.
"""

import argparse
import csv
import hashlib
import io
import json
from collections import defaultdict
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

from evals.capability import capture_hard, qualify, qualify_extreme
from evals.capability.network import Reject

type Data = dict[str, Any]
QUANTILES = (10, 25, 50, 75, 90)


def distribution(values: Sequence[float], at_least: tuple[float, ...] = ()) -> Data:
    """Nearest-rank quantiles and how many values reach each threshold."""
    ordered = sorted(values)
    result: Data = {"n": len(ordered)}
    if ordered:
        result |= {"min": ordered[0], "max": ordered[-1]}
        for q in QUANTILES:
            result[f"p{q}"] = ordered[max(0, -(-q * len(ordered) // 100) - 1)]
    if at_least:
        result["at_least"] = {f"{t:g}": sum(v >= t for v in ordered) for t in at_least}
    return result


def _json_files(folder: Path) -> Iterator[Data]:
    for path in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        try:
            yield json.loads(path.read_bytes())
        except ValueError:
            continue


def _families(root: Path) -> dict[str, tuple[str, str]]:
    """Cache key of each journal URL -> (row, family); the journals name both, files neither."""
    found: dict[str, tuple[str, str]] = {}
    for name in ("draw-journal.jsonl", "trial-journal.jsonl"):
        path = root / name
        if not path.is_file():
            continue
        for line in path.read_text().splitlines():
            event = json.loads(line) if line.strip() else {}
            family = event.get("pool") or event.get("source")
            for url in (event.get("url"), event.get("source_url")):
                if isinstance(url, str) and family:
                    found[hashlib.sha256(url.encode()).hexdigest()] = (event["row"], family)
    return found


def rendered(root: Path) -> Data:
    """Page lengths, plain-HTML shares and deep code blocks of every stored render."""
    result: Data = {}
    for folder in ("rendered", "browser-ua-rendered"):
        lengths, shares, passing = [], [], 0
        for snap in _json_files(root / folder):
            text, plain = snap.get("text") or "", snap.get("plain") or ""
            lengths.append(len(text))
            shared, total = qualify.shared_runs(text, plain)
            if total:
                shares.append(shared / total)
                passing += (
                    len(text) >= qualify_extreme.JS_MIN_RENDERED_CHARS
                    and shared / total <= qualify_extreme.JS_MAX_SHARE
                )
        result[folder] = {
            "characters": distribution(
                lengths,
                (
                    qualify_extreme.CODE_PAGE_MIN_CHARS,
                    200_000,
                    qualify_extreme.LONG_PAGE_MIN_CHARS,
                ),
            ),
            "plain_share": distribution(shares, (0.2,)),
            "very_hard_javascript": passing,
        }
    result["code_on_long_pages"] = code_offsets(root / "rendered")
    return result


def code_offsets(folder: Path) -> Data:
    offsets, unmatched, ambiguous, deep_pages, pages = [], 0, 0, 0, 0
    for snap in _json_files(folder):
        text = snap.get("text") or ""
        if len(text) < qualify_extreme.CODE_PAGE_MIN_CHARS:
            continue
        pages += 1
        deep = False
        for _, code in snap.get("code") or []:
            needle = code.strip()
            if not qualify.code_fits(code) or not needle:
                continue
            first = text.find(needle)
            if first < 0:
                unmatched += 1
            elif text.find(needle, first + 1) >= 0:
                ambiguous += 1
            else:
                offsets.append(first)
                deep |= first >= qualify_extreme.CODE_MIN_OFFSET
        deep_pages += deep
    return {
        "pages": pages,
        "pages_with_a_deep_block": deep_pages,
        "single_match_offsets": distribution(offsets, (qualify_extreme.CODE_MIN_OFFSET,)),
        "unmatched_blocks": unmatched,
        "ambiguous_blocks": ambiguous,
    }


def pdfs(root: Path, families: dict[str, tuple[str, str]]) -> Data:
    counts: dict[str, list[float]] = defaultdict(list)
    unreadable = 0
    folder = root / "pdf"
    for path in sorted(folder.iterdir()) if folder.is_dir() else []:
        if path.suffix:
            continue  # the fetch-time stamps beside each file
        family = families.get(path.name, ("", "unmatched"))[1]
        try:
            counts[family].append(capture_hard.pdf_pages(path))
        except ModuleNotFoundError:
            return {"unavailable": "pdfplumber is not installed"}
        except Reject:
            unreadable += 1
    floor = (20, qualify_extreme.PDF_MIN_PAGES)
    return {
        "pages_by_family": {f: distribution(v, floor) for f, v in sorted(counts.items())},
        "unreadable": unreadable,
    }


def _cached(root: Path, key: str) -> bytes | None:
    body, meta = root / "http" / key, root / "http" / f"{key}.json"
    if not body.is_file() or not meta.is_file() or json.loads(meta.read_bytes())[0] != 200:
        return None
    return body.read_bytes()


def data_files(root: Path, families: dict[str, tuple[str, str]]) -> Data:
    sheets, later, rows = [], [], []
    unreadable = {"xlsx": 0, "csv": 0}
    for key, (row, family) in sorted(families.items()):
        blob = _cached(root, key) if row == "B3" and family in {"csv", "xlsx"} else None
        if blob is None:
            continue
        if family == "xlsx":
            try:
                states = capture_hard.sheets(blob)
            except Reject:
                unreadable["xlsx"] += 1
                continue
            sheets.append(sum(state == "visible" for _, state in states))
            later.append(sum(state == "visible" for _, state in states[1:]))
        else:
            text = blob.decode("utf-8", errors="replace")
            try:
                rows.append(
                    sum(1 for record in csv.reader(io.StringIO(text, newline="")) if record) - 1
                )
            except csv.Error:
                # An oversized field, for one; a bare \r line end is read since newline="".
                unreadable["csv"] += 1
    return {
        "xlsx_visible_sheets": distribution(sheets, (2,)),
        "xlsx_later_visible_sheets": distribution(later, (1,)),
        "xlsx_unreadable": unreadable["xlsx"],
        "csv_unreadable": unreadable["csv"],
        "csv_data_rows": distribution(
            rows, (50, qualify_extreme.CSV_MIN_ROWS, qualify_extreme.CSV_SKIPPED_ROWS + 1)
        ),
    }


def videos(root: Path) -> Data:
    """Durations from the cached player replies, one per video."""
    seconds: dict[str, float] = {}
    folder = root / "player"
    for path in sorted(folder.iterdir()) if folder.is_dir() else []:
        if path.suffix:
            continue
        try:
            details = json.loads(path.read_bytes()).get("videoDetails") or {}
            seconds[str(details["videoId"])] = int(details["lengthSeconds"])
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
    values = list(seconds.values())
    within = sum(
        qualify_extreme.VIDEO_MIN_SECONDS < v <= qualify_extreme.VIDEO_MAX_SECONDS for v in values
    )
    return {
        "seconds": distribution(values, (300, 3_600, 7_200, 14_400)),
        "very_hard_range": within,
        "r8_added": sum(
            qualify_extreme.R8_MIN_SECONDS < v <= qualify_extreme.VIDEO_MIN_SECONDS for v in values
        ),
    }


def measure(root: Path) -> Data:
    families = _families(root)
    return {
        "rendered": rendered(root),
        "pdf": pdfs(root, families),
        "data_files": data_files(root, families),
        "video": videos(root),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("private", type=Path, help="a private draw or source-trial folder")
    args = parser.parse_args()
    if not args.private.is_dir():
        parser.error("not a folder")
    print(json.dumps(measure(args.private), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
